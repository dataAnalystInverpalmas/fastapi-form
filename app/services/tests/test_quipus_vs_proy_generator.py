import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from app.core.settings import settings
from app.services.etl_jobs.quipus_vs_proy_generator import (
    _attach_plano_pico,
    _build_quipus_export,
    _load_plano_data,
    _load_quipus_data,
    _notify_cumplimiento_khipus,
)


class QuipusVsProySchemaTests(unittest.TestCase):
    def test_load_plano_data_accepts_programada_arranque_column(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path = os.path.join(tmpdir, "tika-plano-siembra-prueba.csv")
            pd.DataFrame(
                [{
                    "Finca": "001",
                    "Bloque": "10",
                    "Variedad": "Rosa",
                    "Flor": "CLA",
                    "Estado": "Sembrada",
                    "Semana": 2501,
                    "S. arranque programada": 2515,
                    "S. arranque real": 2516,
                    "Fiesta (pico)": "2025",
                    "Esquejes sembrados": 120,
                }]
            ).to_csv(csv_path, index=False)

            original_path = settings.QUIPUS_PLANO_PATH
            settings.QUIPUS_PLANO_PATH = csv_path
            try:
                df_plano_group_s, df_plano_group_a, df_plano_final, df_nplantas = _load_plano_data(2500)
            finally:
                settings.QUIPUS_PLANO_PATH = original_path

        self.assertFalse(df_plano_group_s.empty)
        self.assertIn("farranque", df_plano_group_s.columns)
        self.assertFalse(df_nplantas.empty)
        self.assertEqual(df_nplantas.iloc[0]["cosecha"], "2025")

    def test_attach_plano_pico_no_duplica_cuando_arrancadas_y_sembradas_tienen_otro_pico(self) -> None:
        # Caso real: Mandalay bloque 40, misma semana de siembra, camas
        # arrancadas con pico JL2627 y sembradas con JL2628.
        keys = {"finca": "001", "bloque": 40, "variedad": "MANDALAY", "semana": 2551}
        df_plano_final = pd.DataFrame(
            [
                {**keys, "estado": "arrancada", "pico": "JL2627"},
                {**keys, "estado": "sembrada", "pico": "JL2628"},
            ]
        )
        df_quipus_mix = pd.DataFrame(
            [{**keys, "estado": "Sembrada", "semana_de_produccion": 2649, "cantidad": 952.81}]
        )

        out = _attach_plano_pico(df_quipus_mix, df_plano_final)

        self.assertEqual(out["pico"].tolist(), ["JL2628"])
        self.assertAlmostEqual(out["cantidad"].sum(), 952.81)

    def test_attach_plano_pico_usa_cualquier_estado_si_no_hay_pico_del_mismo_estado(self) -> None:
        keys = {"finca": "001", "bloque": 21, "variedad": "BIZET", "semana": 2607}
        df_plano_final = pd.DataFrame([{**keys, "estado": "arrancada", "pico": "AG2633"}])
        df_quipus_mix = pd.DataFrame(
            [{**keys, "estado": "Sembrada", "semana_de_produccion": 2649, "cantidad": 10.0}]
        )

        out = _attach_plano_pico(df_quipus_mix, df_plano_final)

        self.assertEqual(out["pico"].tolist(), ["AG2633"])

    def test_attach_plano_pico_usa_pico_de_tika_y_no_duplica(self) -> None:
        # Caso real: PALERMO bloque 2 PIGEON siembra 2629, el plano tiene 6
        # picos viejos en la misma llave; Tika dice OC2544 y la cantidad
        # (15238) no debe repetirse en cada pico del plano.
        keys = {"finca": "002", "bloque": 2, "variedad": "PIGEON", "semana": 2629}
        df_plano_final = pd.DataFrame(
            [{**keys, "estado": "sembrada", "pico": p} for p in ["DI2550", "NO2545", "OC2543", "OC2544"]]
        )
        df_quipus_mix = pd.DataFrame(
            [
                {**keys, "estado": "Sembrada", "semana_de_produccion": 2701, "cantidad": 15238.08, "pico_tika": "OC2544"},
                {**keys, "bloque": 3, "estado": "Sembrada", "semana_de_produccion": 2701, "cantidad": 5.0, "pico_tika": pd.NA},
            ]
        )
        df_plano_final = pd.concat(
            [df_plano_final, pd.DataFrame([{**keys, "bloque": 3, "estado": "sembrada", "pico": "SE2637"}])],
            ignore_index=True,
        )

        out = _attach_plano_pico(df_quipus_mix, df_plano_final)

        self.assertEqual(sorted(out["pico"].tolist()), ["OC2544", "SE2637"])
        self.assertAlmostEqual(out["cantidad"].sum(), 15243.08)
        self.assertNotIn("pico_tika", out.columns)

    def test_load_plano_data_conserva_estado_en_plano_final(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path = os.path.join(tmpdir, "tika-plano-siembra-prueba.csv")
            base = {
                "Finca": "001", "Bloque": "40", "Variedad": "MANDALAY", "Flor": "CLA", "Semana": 2551,
                "S. arranque programada": 2615, "S. arranque real": 2616, "Esquejes sembrados": 944,
            }
            pd.DataFrame(
                [
                    {**base, "Estado": "Arrancada", "Fiesta (pico)": "JL2627"},
                    {**base, "Estado": "Sembrada", "Fiesta (pico)": "JL2628"},
                ]
            ).to_csv(csv_path, index=False)

            original_path = settings.QUIPUS_PLANO_PATH
            settings.QUIPUS_PLANO_PATH = csv_path
            try:
                _, _, df_plano_final, _ = _load_plano_data(2500)
            finally:
                settings.QUIPUS_PLANO_PATH = original_path

        pares = sorted(zip(df_plano_final["estado"], df_plano_final["pico"]))
        self.assertEqual(pares, [("arrancada", "JL2627"), ("sembrada", "JL2628")])

    def test_load_quipus_data_accepts_proyeccion_khipus_column(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            pd.DataFrame(
                [{
                    "Finca": "001",
                    "Variedad": "Rosa",
                    "Color": "Rojo",
                    "Flor": "CLA",
                    "Estado": "Sembrada",
                    "Semana de siembra": 2501,
                    "Semana de producción": 2510,
                    "Bloque": "10",
                    "Edad": 9,
                    "Proyección khipus": 150,
                }]
            ).to_csv(os.path.join(tmpdir, "tika-quipus2640.csv"), index=False)

            original_dir = settings.QUIPUS_TIKA_DIR
            original_prefix = settings.QUIPUS_TIKA_FILE_PREFIX
            settings.QUIPUS_TIKA_DIR = tmpdir
            settings.QUIPUS_TIKA_FILE_PREFIX = "tika-quipus"
            try:
                df_quipus = _load_quipus_data(2640)
            finally:
                settings.QUIPUS_TIKA_DIR = original_dir
                settings.QUIPUS_TIKA_FILE_PREFIX = original_prefix

        self.assertIn("cantidad", df_quipus.columns)
        self.assertEqual(int(df_quipus["cantidad"].sum()), 150)

    def _load_quipus_cantidades(self, valores: list[str]) -> pd.Series:
        with tempfile.TemporaryDirectory() as tmpdir:
            pd.DataFrame(
                [{
                    "Finca": "001",
                    "Variedad": "Rosa",
                    "Color": "Rojo",
                    "Flor": "CLA",
                    "Estado": "Sembrada",
                    "Semana de siembra": 2501,
                    "Semana de producción": 2510 + i,
                    "Bloque": "10",
                    "Edad": 9 + i,
                    "Proyección khipus": valor,
                } for i, valor in enumerate(valores)]
            ).to_csv(os.path.join(tmpdir, "tika-quipus2640.csv"), index=False)

            original_dir = settings.QUIPUS_TIKA_DIR
            original_prefix = settings.QUIPUS_TIKA_FILE_PREFIX
            settings.QUIPUS_TIKA_DIR = tmpdir
            settings.QUIPUS_TIKA_FILE_PREFIX = "tika-quipus"
            try:
                df_quipus = _load_quipus_data(2640)
            finally:
                settings.QUIPUS_TIKA_DIR = original_dir
                settings.QUIPUS_TIKA_FILE_PREFIX = original_prefix
        return df_quipus.sort_values("edad")["cantidad"].reset_index(drop=True)

    def test_load_quipus_data_reads_spanish_number_format(self) -> None:
        # Tika exporto la semana 2652 con "." de miles y "," decimal.
        cantidades = self._load_quipus_cantidades(["0", "130,72", "12.345,6", "2500"])
        self.assertEqual(cantidades.tolist(), [0.0, 130.72, 12345.6, 2500.0])

    def test_load_quipus_data_reads_english_number_format(self) -> None:
        cantidades = self._load_quipus_cantidades(["0", "130.72", "12,345.6", "2500"])
        self.assertEqual(cantidades.tolist(), [0.0, 130.72, 12345.6, 2500.0])


class QuipusExportTests(unittest.TestCase):
    def _quipus_row(self, variedad: str) -> dict:
        return {
            "finca": "001",
            "flor": "CLA",
            "bloque": "10",
            "cosecha": "2025",
            "variedad": variedad,
            "sem_prod": 2601,
            "edad": 20,
            "cantidad": 100,
            "tipo": "proyección",
            "fuente": "quipus",
            "nfiesta": "25",
        }

    def test_build_quipus_export_agrega_codigo_y_nombre_con_espacios(self) -> None:
        df_quipus = pd.DataFrame([self._quipus_row("SUPER_KING")])
        df_codigos = pd.DataFrame([{"codigo": "12", "nombre": "SUPER KING"}])

        out = _build_quipus_export(df_quipus, df_codigos)

        self.assertIn("codigo", out.columns)
        self.assertEqual(len(out), 1)
        self.assertEqual(out.iloc[0]["codigo"], "12")
        self.assertEqual(out.iloc[0]["variedad"], "SUPER KING")
        self.assertEqual(out.iloc[0]["edad"], 20)
        self.assertNotIn("variedad_nombre", out.columns)

    def test_build_quipus_export_descarta_variedades_sin_codigo(self) -> None:
        df_quipus = pd.DataFrame([self._quipus_row("SUPER_KING")])
        df_codigos = pd.DataFrame([{"codigo": "12", "nombre": "OTRA_VARIEDAD"}])

        out = _build_quipus_export(df_quipus, df_codigos)

        self.assertTrue(out.empty)


class CumplimientoEmailTests(unittest.TestCase):
    def _notify(self, excel_path: Path, semana: int, mock_send) -> None:
        with patch(
            "app.services.etl_jobs.quipus_vs_proy_generator.settings.QUIPUS_CUMPLIMIENTO_EMAILS",
            ["estadistica@inverpalmas.com"],
        ), patch("app.services.etl_jobs.quipus_vs_proy_generator.send_email", mock_send):
            _notify_cumplimiento_khipus(excel_path=excel_path, row_count=3, enviar_email=True, semana=semana)

    def test_sends_only_once_per_week(self) -> None:
        from unittest.mock import MagicMock

        with tempfile.TemporaryDirectory() as tmpdir:
            excel_path = Path(tmpdir) / "cumplimiento_khipus_10_semanas.xlsx"
            excel_path.write_bytes(b"")
            mock_send = MagicMock()

            self._notify(excel_path, 2640, mock_send)
            # Segunda corrida del paso 1 en la misma semana (tras subir ajustes a Tika).
            self._notify(excel_path, 2640, mock_send)
            self.assertEqual(mock_send.call_count, 1)

            self._notify(excel_path, 2641, mock_send)
            self.assertEqual(mock_send.call_count, 2)

    def test_failed_send_does_not_mark_week_as_sent(self) -> None:
        from unittest.mock import MagicMock

        with tempfile.TemporaryDirectory() as tmpdir:
            excel_path = Path(tmpdir) / "cumplimiento_khipus_10_semanas.xlsx"
            excel_path.write_bytes(b"")

            self._notify(excel_path, 2640, MagicMock(side_effect=RuntimeError("smtp caido")))
            mock_send = MagicMock()
            self._notify(excel_path, 2640, mock_send)
            mock_send.assert_called_once()


if __name__ == "__main__":
    unittest.main()
