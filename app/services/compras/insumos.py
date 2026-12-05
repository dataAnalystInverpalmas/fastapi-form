"""Referencias de insumos de Compras para la macro RecuperarDatosInsumos.

Reemplaza la consulta que la macro del "Programa De Fumigacion Rosas" hacia
por ODBC de Visual FoxPro:

    SELECT alltrim(rnombre) AS producto, medida, dosis,
           nvl(b.anombre,'') AS blanco_biologico, ulticomp AS valor_unitario,
           rcodigo AS referencia, densid AS densidad, laborat AS laboratorio,
           0 AS precio, toxicol AS categoria, nvl(c.anombre,'') AS tipo_producto,
           ingactivo, activo
    FROM invmaest
    LEFT JOIN blancob  b ON invmaest.blancob  = b.acodigo
    LEFT JOIN quimicos c ON invmaest.producto = c.acodigo
    WHERE (grupoinv = '1I' OR grupo2 = '1I') AND !empty(rnombre)
    ORDER BY activo DESC, rnombre

Los archivos se abren solo para lectura (dbfread usa "rb" y no bloquea ni
copia nada); los registros borrados se omiten (comportamiento por defecto de
dbfread).
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Iterable

from dbfread import DBF, FieldParser

from app.core.settings import settings
from app.services.utils.pathing import normalize_path_for_runtime

TABLAS = ("invmaest.dbf", "blancob.dbf", "quimicos.dbf")
GRUPO_INSUMOS = "1I"

COLUMNAS = [
    "producto",
    "medida",
    "dosis",
    "blanco_biologico",
    "valor_unitario",
    "referencia",
    "densidad",
    "laboratorio",
    "precio",
    "categoria",
    "tipo_producto",
    "ingactivo",
    "activo",
]
COLUMNAS_NUMERICAS = {"dosis", "valor_unitario", "densidad", "precio"}


class ComprasDbfNoDisponible(Exception):
    """Ninguna carpeta configurada tiene los tres DBF (o no se pudo leer)."""


@dataclass(frozen=True)
class CarpetaCompras:
    configurada: str  # como esta en COMPRAS_DBF_DIRS
    runtime: str  # ruta real en este proceso (montaje CIFS en Docker)
    archivos: dict[str, str]  # nombre en minusculas -> ruta real


class _ParserTolerante(FieldParser):
    """Un numerico ilegible no debe tumbar toda la lectura: vale None (-> 0)."""

    def parseN(self, field, data):  # noqa: N802 (nombre impuesto por dbfread)
        try:
            return super().parseN(field, data)
        except ValueError:
            return None

    def parseF(self, field, data):  # noqa: N802
        try:
            return super().parseF(field, data)
        except ValueError:
            return None


def _texto(valor: Any) -> str:
    if valor is None:
        return ""
    return str(valor).replace("\x1a", "").strip()


def _numero(valor: Any) -> float:
    if valor is None or valor == "":
        return 0.0
    try:
        numero = float(valor)
    except (TypeError, ValueError):
        return 0.0
    return numero if math.isfinite(numero) else 0.0


def directorios_configurados() -> list[str]:
    return [parte.strip() for parte in str(settings.COMPRAS_DBF_DIRS or "").split(";") if parte.strip()]


def _archivos_en(directorio: str) -> dict[str, str] | None:
    """Rutas de los tres DBF en el directorio (sin distinguir mayusculas).

    Se resuelve con listdir y no con DBF(ignorecase=True) porque el glob que
    usa dbfread no encuentra los archivos en rutas UNC de Windows.
    """
    try:
        nombres = os.listdir(directorio)
    except OSError:
        return None
    por_nombre = {nombre.lower(): nombre for nombre in nombres}
    if not all(tabla in por_nombre for tabla in TABLAS):
        return None
    return {tabla: os.path.join(directorio, por_nombre[tabla]) for tabla in TABLAS}


def encontrar_carpeta() -> CarpetaCompras:
    revisadas: list[str] = []
    for configurada in directorios_configurados():
        runtime = normalize_path_for_runtime(configurada)
        archivos = _archivos_en(runtime)
        if archivos:
            return CarpetaCompras(configurada=configurada, runtime=runtime, archivos=archivos)
        revisadas.append(configurada if runtime == configurada else f"{configurada} ({runtime})")
    raise ComprasDbfNoDisponible(
        "No se encontraron invmaest.dbf, blancob.dbf y quimicos.dbf en ninguna carpeta de "
        f"COMPRAS_DBF_DIRS. Revisadas: {'; '.join(revisadas) or '(ninguna configurada)'}. "
        "Verifique que la carpeta de red de Compras este disponible para el servidor."
    )


def _leer(ruta: str) -> Iterable[dict[str, Any]]:
    tabla = DBF(
        ruta,
        encoding=(settings.COMPRAS_DBF_ENCODING or "").strip() or None,
        char_decode_errors="replace",
        ignore_missing_memofile=True,
        parserclass=_ParserTolerante,
        load=False,
    )
    for registro in tabla:
        yield {str(campo).lower(): valor for campo, valor in registro.items()}


def _catalogo(ruta: str) -> dict[str, str]:
    catalogo: dict[str, str] = {}
    for registro in _leer(ruta):
        # Como un LEFT JOIN con un solo match: si un codigo se repite, gana el primero.
        catalogo.setdefault(_texto(registro.get("acodigo")), _texto(registro.get("anombre")))
    catalogo.pop("", None)
    return catalogo


def construir_insumos(
    invmaest: Iterable[dict[str, Any]],
    blancos: dict[str, str],
    quimicos: dict[str, str],
) -> list[dict[str, Any]]:
    filas: list[dict[str, Any]] = []
    for r in invmaest:
        if GRUPO_INSUMOS not in (_texto(r.get("grupoinv")), _texto(r.get("grupo2"))):
            continue
        producto = _texto(r.get("rnombre"))
        if not producto:
            continue
        filas.append(
            {
                "producto": producto,
                "medida": _texto(r.get("medida")),
                "dosis": _numero(r.get("dosis")),
                "blanco_biologico": blancos.get(_texto(r.get("blancob")), ""),
                "valor_unitario": _numero(r.get("ulticomp")),
                "referencia": _texto(r.get("rcodigo")),
                "densidad": _numero(r.get("densid")),
                "laboratorio": _texto(r.get("laborat")),
                "precio": 0.0,
                "categoria": _texto(r.get("toxicol")),
                "tipo_producto": quimicos.get(_texto(r.get("producto")), ""),
                "ingactivo": _texto(r.get("ingactivo")),
                "activo": _texto(r.get("activo")),
            }
        )
    # ORDER BY activo DESC, rnombre (sort estable: primero el criterio secundario).
    filas.sort(key=lambda fila: fila["producto"])
    filas.sort(key=lambda fila: fila["activo"], reverse=True)
    return filas


def obtener_insumos() -> tuple[CarpetaCompras, list[dict[str, Any]]]:
    carpeta = encontrar_carpeta()
    try:
        blancos = _catalogo(carpeta.archivos["blancob.dbf"])
        quimicos = _catalogo(carpeta.archivos["quimicos.dbf"])
        filas = construir_insumos(_leer(carpeta.archivos["invmaest.dbf"]), blancos, quimicos)
    except OSError as exc:
        raise ComprasDbfNoDisponible(
            f"No se pudieron leer los DBF de Compras en {carpeta.configurada}: {exc}"
        ) from exc
    return carpeta, filas


def hora_servidor() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def formato_numero(valor: float) -> str:
    """Punto decimal, sin miles ni notacion cientifica (lo lee Val() de VBA)."""
    numero = _numero(valor)
    if numero == 0:
        return "0"
    texto = format(Decimal(repr(numero)), "f")
    if "." in texto:
        texto = texto.rstrip("0").rstrip(".")
    return texto


def _texto_tsv(valor: Any) -> str:
    return str(valor).replace("\t", " ").replace("\r", " ").replace("\n", " ")


def a_tsv(filas: Iterable[dict[str, Any]]) -> str:
    lineas = ["\t".join(COLUMNAS)]
    for fila in filas:
        lineas.append(
            "\t".join(
                formato_numero(fila[col]) if col in COLUMNAS_NUMERICAS else _texto_tsv(fila[col])
                for col in COLUMNAS
            )
        )
    return "\n".join(lineas) + "\n"
