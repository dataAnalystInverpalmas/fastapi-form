import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from app.services.etl_jobs import asignar_bloques_tika_generator as gen

PROY = ["SemanaProducion", "Variedad", "Cantidad", "SemanaSiembra", "Finca", "Bloque", "Nave", "Tabla", "Cama",
        "Fiesta", "CantidadSembrada", "Flor", "CicloSiembra"]


def _fake_query(sql: str):
    if "FROM programf" in sql:
        assert "p.estado = 1" in sql
        return [
            (2701, "DON PEDRO", 2, "INVERPALMAS", 16, "JL2728", 9600),
            (2701, "DON PEDRO", 2, "PALERMO", 3, "JL2728", 3840),
            (2701, "CUTE", 2, "INVERPALMAS", 34, "JL2728", 960),
            (2701, "CUTE", 1, "PALERMO", 28, "JL2728", 1920),
        ]
    if "FROM plane" in sql:
        return [("PALERMO", 23, 1, "A", cama, "RODAS", 2640, "AB2715", "1PICO") for cama in (1, 2)]
    lunes = pd.date_range("2026-01-05", "2028-12-25", freq="7D")
    iso = [f.isocalendar() for f in lunes]
    return [((i.year - 2000) * 100 + i.week, f, i.year, f.month, i.week) for f, i in zip(lunes, iso)]


class AsignarBloquesTikaTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.carpeta = Path(tmp.name) / "610"
        self.carpeta.mkdir()
        pd.DataFrame(
            [
                ["DON_PEDRO", "PALERMO", "2", "13.440", "2701"],
                ["CUTE", "PALERMO", "2", "1920", "2701"],
                ["CUTE", "PALERMO", "2", "1920", "2801"],
            ],
            columns=["Variedad", "Finca", "Ciclo", "Cantidad", "Semana"],
        ).to_csv(self.carpeta / "esquejes_futuros.csv", index=False)
        cama = ["2640", "PALERMO", "23", "1", "A"]
        futura = ["", "", "", "", "OTROS", "", "CLAVEL", "2"]
        pd.DataFrame(
            [
                ["2653", "RODAS", "999", *cama, "1", "AB2715", "900", "CLAVEL", "2"],
                ["2702", "RODAS", "50", *cama, "1", "AB2715", "900", "CLAVEL", "2"],
                ["2704", "RODAS", "20", *cama, "2", "AB2715", "880", "CLAVEL", "2"],
                ["2721", "DON_PEDRO", "101", "2701", "PALERMO", *futura],
                ["2721", "CUTE", "33", "2701", "PALERMO", *futura],
                ["2821", "CUTE", "44", "2801", "PALERMO", *futura],
            ],
            columns=PROY,
        ).to_csv(self.carpeta / "proy2.csv", index=False)
        with (
            patch.object(gen.settings, "ASIGNAR_BLOQUES_TIKA_DIR", tmp.name),
            patch.object(gen, "execute_query", side_effect=_fake_query),
            self.assertLogs(gen.logger, "WARNING"),
        ):
            self.output = gen.generate_asignar_bloques_tika({"modelo_tika": 610, "semana_inicio": 2701})
        self.pto = pd.read_excel(self.output, dtype={"finca": str})

    def test_formato_pto(self):
        self.assertEqual(Path(self.output).name, "Pto 2027 modelo 610.xlsx")
        self.assertEqual(list(pd.read_excel(self.output, sheet_name=None)), ["Sheet1"])
        self.assertEqual(self.pto.columns.tolist(), gen.COLUMNAS_PTO)

    def test_futuras_usan_finca_bloque_y_cosecha_de_programf(self):
        df = self.pto[(self.pto.nvari == "DON_PEDRO") & (self.pto.tallos > 0)]
        self.assertEqual(
            list(zip(df.finca, df.bloque, df.matas, df.tallos, df.cosecha, df.tsiembra, df.sembrado)),
            [("001", 16, 9600, 72, "JL2728", "CONTINUA", False), ("002", 3, 3840, 29, "JL2728", "CONTINUA", False)],
        )
        # Cruza por ciclo, y si difieren las plantas manda el total de Tika.
        cute = self.pto[self.pto.nvari == "CUTE"]
        self.assertEqual(cute[["finca", "bloque", "matas"]].drop_duplicates().values.tolist(), [["001", 34, 1920]])
        # Semanas desde la siembra hasta la ultima produccion, con ceros.
        self.assertEqual(cute.edad.tolist(), list(range(21)))

    def test_actuales_agrupan_camas_con_datos_de_plane(self):
        df = self.pto[self.pto.sembrado]
        self.assertEqual(df.aass.tolist(), [2701, 2702, 2703, 2704])
        self.assertEqual(df.tallos.tolist(), [0, 50, 0, 20])
        self.assertEqual(df.edad.tolist(), [14, 15, 16, 17])  # 2026 tiene 53 semanas
        self.assertEqual(
            df[["matas", "matas_cosecha", "cosecha", "tsiembra"]].drop_duplicates().values.tolist(),
            [[1780, 1780, "AB2715", "1PICO"]],
        )

    def test_sin_programa_va_a_control(self):
        self.assertFalse((self.pto.semanasiembra == 2801).any())
        control = pd.read_csv(self.carpeta / "Pto 2027 modelo 610 - control.csv")
        fila = control[control.observacion == gen.SIN_PROGRAMA].iloc[0]
        self.assertEqual((fila.semana, fila.plantas_tika, fila.tallos), (2801, 1920, 44))
        self.assertEqual(len(control), 2)


if __name__ == "__main__":
    unittest.main()
