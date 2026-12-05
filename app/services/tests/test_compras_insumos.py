import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from app.routes import compras as compras_routes
from app.services.compras import insumos
from app.services.compras.insumos import (
    COLUMNAS,
    ComprasDbfNoDisponible,
    a_tsv,
    construir_insumos,
    formato_numero,
)


def _registro(**valores):
    base = {
        "rcodigo": "R1", "rnombre": "PRODUCTO", "grupoinv": "1I", "grupo2": "", "medida": "LT",
        "dosis": 1.5, "ulticomp": 1000.0, "densid": 1.0, "laborat": "LAB", "toxicol": "III",
        "ingactivo": "X", "activo": "S", "blancob": "", "producto": "",
    }
    base.update(valores)
    return base


class ConstruirInsumosTests(unittest.TestCase):
    def test_filtra_grupo_y_nombre_vacio(self):
        filas = construir_insumos(
            [
                _registro(rcodigo="A", grupoinv="1I"),
                _registro(rcodigo="B", grupoinv="AF", grupo2="1I "),
                _registro(rcodigo="C", grupoinv="AF", grupo2=""),
                _registro(rcodigo="D", rnombre="  \x1a "),
            ],
            {},
            {},
        )
        self.assertEqual([f["referencia"] for f in filas], ["A", "B"])

    def test_joins_con_claves_sin_espacios_y_textos_limpios(self):
        filas = construir_insumos(
            [_registro(rnombre="  ROSAL\x1a  ", blancob="BOTRY ", producto=" Fungi", laborat=None)],
            {"BOTRY": "BOTRYTIS"},
            {"Fungi": "Fungicida"},
        )
        fila = filas[0]
        self.assertEqual(fila["producto"], "ROSAL")
        self.assertEqual(fila["blanco_biologico"], "BOTRYTIS")
        self.assertEqual(fila["tipo_producto"], "Fungicida")
        self.assertEqual(fila["laboratorio"], "")
        self.assertEqual(list(fila), COLUMNAS)

    def test_join_sin_match_queda_vacio(self):
        fila = construir_insumos([_registro(blancob="NOEXI", producto="Nada")], {}, {})[0]
        self.assertEqual((fila["blanco_biologico"], fila["tipo_producto"]), ("", ""))

    def test_numeros_vacios_o_invalidos_son_cero(self):
        fila = construir_insumos([_registro(dosis=None, ulticomp="abc", densid=float("nan"))], {}, {})[0]
        self.assertEqual((fila["dosis"], fila["valor_unitario"], fila["densidad"], fila["precio"]), (0.0, 0.0, 0.0, 0.0))

    def test_orden_activo_desc_y_nombre(self):
        filas = construir_insumos(
            [
                _registro(rnombre="B", activo="N"),
                _registro(rnombre="C", activo="S"),
                _registro(rnombre="A", activo="N"),
                _registro(rnombre="A", activo="S"),
            ],
            {},
            {},
        )
        self.assertEqual([(f["activo"], f["producto"]) for f in filas], [("S", "A"), ("S", "C"), ("N", "A"), ("N", "B")])


class TsvTests(unittest.TestCase):
    def test_formato_numero(self):
        self.assertEqual(formato_numero(1300000.0), "1300000")
        self.assertEqual(formato_numero(0.0000001), "0.0000001")
        self.assertEqual(formato_numero(1.25), "1.25")
        self.assertEqual(formato_numero(1e20), "100000000000000000000")
        self.assertEqual(formato_numero(-0.0), "0")

    def test_tsv_encabezado_y_textos_sin_separadores(self):
        fila = construir_insumos([_registro(ingactivo="a\tb\r\nc", dosis=2.5)], {}, {})[0]
        lineas = a_tsv([fila]).split("\n")
        self.assertEqual(lineas[0].split("\t"), COLUMNAS)
        valores = lineas[1].split("\t")
        self.assertEqual(len(valores), len(COLUMNAS))
        self.assertEqual(valores[COLUMNAS.index("ingactivo")], "a b  c")
        self.assertEqual(valores[COLUMNAS.index("dosis")], "2.5")


class CarpetaYEndpointsTests(unittest.TestCase):
    def test_usa_la_primera_carpeta_con_los_tres_archivos_sin_importar_mayusculas(self):
        with tempfile.TemporaryDirectory() as vacia, tempfile.TemporaryDirectory() as buena:
            for nombre in ("INVMAEST.DBF", "BlancoB.dbf", "quimicos.DBF"):
                open(os.path.join(buena, nombre), "wb").close()
            with patch.object(insumos.settings, "COMPRAS_DBF_DIRS", f"{vacia}; ;{buena}"):
                carpeta = insumos.encontrar_carpeta()
        self.assertEqual(carpeta.configurada, buena)
        self.assertTrue(carpeta.archivos["invmaest.dbf"].endswith("INVMAEST.DBF"))

    def test_sin_archivos_responde_503(self):
        with tempfile.TemporaryDirectory() as vacia, patch.object(insumos.settings, "COMPRAS_DBF_DIRS", vacia):
            with self.assertRaises(ComprasDbfNoDisponible):
                insumos.encontrar_carpeta()
            with self.assertRaises(HTTPException) as ctx:
                compras_routes.insumos_tsv()
            self.assertEqual(ctx.exception.status_code, 503)
            self.assertEqual(compras_routes.salud().status_code, 503)

    def test_api_key_opcional(self):
        with patch.dict(os.environ, {"INSUMOS_API_KEY": ""}):
            compras_routes.verificar_api_key(None)  # sin clave configurada no se exige
        with patch.dict(os.environ, {"INSUMOS_API_KEY": "secreta"}):
            compras_routes.verificar_api_key("secreta")
            for enviada in (None, "otra"):
                with self.assertRaises(HTTPException) as ctx:
                    compras_routes.verificar_api_key(enviada)
                self.assertEqual(ctx.exception.status_code, 401)


if __name__ == "__main__":
    unittest.main()
