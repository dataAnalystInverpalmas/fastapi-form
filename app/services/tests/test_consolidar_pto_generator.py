import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from app.services.etl_jobs import consolidar_pto_generator as gen


class ConsolidarPtoTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "610").mkdir()
        lunes = pd.to_datetime(["2027-01-04", "2027-01-11"])
        self.calendario = pd.DataFrame(
            {"aass": [2701, 2702], "fecha": lunes, "año": 2027, "mes": 1, "semana": [1, 2]}
        )
        clavel = self.calendario.assign(
            finca="002", bloque=3, flor="CLA", nvari="DON_PEDRO", cosecha="EN2702", matas=960, tallos=[0, 70],
            semanasiembra=2630, sembrado=True,
        )
        clavel.to_excel(self.dir / "610" / "Pto 2027 modelo 610.xlsx", index=False)

    def _correr(self, tallos_tabla, resumen=(10.4, 20.0, 0.0)):
        rosas = self.dir / "rosas.xlsx"
        with pd.ExcelWriter(rosas) as writer:
            pd.DataFrame(
                {"bloque": 1, "flor": "ROS", "nvari": "FREEDOM", "sem": ["01", "02", "53"],
                 "tallos": tallos_tabla, "matas": 500}
            ).to_excel(writer, sheet_name="tabla", index=False)
            pd.DataFrame(
                [
                    ["ESTIMADO"] + [None] * 6,
                    ["FLOR", "VARIEDAD", "BLQ", 1, 2, 53, "TOTAL"],
                    ["ROS", "FREEDOM", 1, *resumen, sum(resumen)],
                    [None, None, None, *resumen, sum(resumen)],
                ]
            ).to_excel(writer, sheet_name="ROSAS 2027", index=False, header=False)
        with (
            patch.object(gen.settings, "ASIGNAR_BLOQUES_TIKA_DIR", str(self.dir)),
            patch.object(gen.settings, "CONSOLIDAR_PTO_ROSAS_PATH", str(rosas)),
            patch.object(gen.settings, "CONSOLIDAR_PTO_OUTPUT_PATH", str(self.dir / "out.xlsx")),
            patch.object(gen, "_load_calendario", return_value=self.calendario),
        ):
            return gen.generate_consolidar_pto({"anio": 2027, "modelo_tika": 610})

    def test_une_clavel_y_rosas_sin_filas_en_cero(self):
        df = pd.read_excel(self._correr([10, 20, 0]), dtype={"finca": str})
        self.assertEqual(df.columns.tolist(), gen.COLUMNAS)
        self.assertEqual(df.tallos.tolist(), [70, 10, 20])
        rosa = df.iloc[1]
        self.assertEqual((rosa.finca, rosa.semana_de_siembra, rosa.sembrado, rosa.aass), ("001", 0, True, 2701))
        self.assertTrue(pd.isna(rosa.cosecha))
        self.assertEqual(df.semana_de_siembra.iloc[0], 2630)

    def test_falla_si_tabla_esta_desactualizada(self):
        with self.assertRaisesRegex(ValueError, "no esta actualizada"):
            self._correr([15, 20, 0])
        self.assertFalse((self.dir / "out.xlsx").exists())

    def test_falla_si_hay_tallos_en_semana_inexistente(self):
        with self.assertRaisesRegex(ValueError, "no existen en 2027"):
            self._correr([10, 20, 5], (10.4, 20.0, 5.0))


if __name__ == "__main__":
    unittest.main()
