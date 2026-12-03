import io
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from app.services.queries import dbf_explorer
from app.services.queries.dbf_explorer import ExplorerError, build_sql, run_sql


class FakeField:
    def __init__(self, name, type_):
        self.name = name
        self.type = type_


class FakeDBFTable:
    def __init__(self, rows, fields):
        self._rows = rows
        self.fields = [FakeField(n, t) for n, t in fields]

    def __iter__(self):
        return iter(self._rows)


FIELDS = [("FINCA", "C"), ("BLOQUE", "C"), ("TALLOS", "N"), ("FECHA", "D"), ("ACTIVO", "L")]
ROWS = [
    {"FINCA": "001", "BLOQUE": "A1", "TALLOS": 10, "FECHA": date(2026, 1, 5), "ACTIVO": True},
    {"FINCA": "001", "BLOQUE": "A2", "TALLOS": 20, "FECHA": date(2026, 1, 12), "ACTIVO": False},
    {"FINCA": "002", "BLOQUE": "B1", "TALLOS": 5, "FECHA": date(2026, 2, 2), "ACTIVO": True},
    {"FINCA": "002", "BLOQUE": "O'Neil", "TALLOS": None, "FECHA": None, "ACTIVO": None},
]


class DbfExplorerTests(unittest.TestCase):
    def setUp(self):
        dbf_explorer._cache.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.tmp.name) / "prueba.dbf")
        Path(self.path).write_bytes(b"x")
        self.patcher = patch(
            "app.services.queries.dbf_explorer._open_dbf_table",
            side_effect=lambda _p: (FakeDBFTable(ROWS, FIELDS), "latin1"),
        )
        self.open_mock = self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.tmp.cleanup()
        dbf_explorer._cache.clear()

    def _run(self, **request):
        return dbf_explorer.execute({"ruta": self.path, **request})

    def test_schema_reports_types_and_total(self):
        schema = dbf_explorer.get_schema(self.path)
        self.assertEqual(schema["total_records"], 4)
        types = {f["name"]: f["type"] for f in schema["fields"]}
        self.assertEqual(types, {"FINCA": "text", "BLOQUE": "text", "TALLOS": "number",
                                 "FECHA": "date", "ACTIVO": "bool"})

    def test_dbf_is_cached_until_file_changes(self):
        dbf_explorer.get_schema(self.path)
        dbf_explorer.get_schema(self.path)
        self.assertEqual(self.open_mock.call_count, 1)
        st = os.stat(self.path)
        os.utime(self.path, ns=(st.st_atime_ns, st.st_mtime_ns + 10_000_000_000))
        dbf_explorer.get_schema(self.path)
        self.assertEqual(self.open_mock.call_count, 2)

    def test_builder_groups_and_aggregates_full_file(self):
        res = self._run(mode="builder", spec={
            "group_by": ["FINCA"],
            "metrics": [{"func": "sum", "column": "TALLOS"}, {"func": "count"}],
        }, limit=1)
        # limit corta filas del resultado, no los datos agregados
        self.assertEqual(res["columns"], ["FINCA", "sum_TALLOS", "conteo"])
        self.assertEqual(res["rows"], [["001", 30, 2]])
        self.assertTrue(res["truncated"])

    def test_builder_filters_by_type(self):
        res = self._run(mode="builder", spec={"filters": [
            {"column": "FECHA", "op": "between", "value": ["2026-01-01", "2026-01-31"]},
            {"column": "TALLOS", "op": "gte", "value": "15"},
        ]})
        self.assertEqual([r[1] for r in res["rows"]], ["A2"])
        self.assertEqual(res["rows"][0][3], "2026-01-12")

    def test_builder_text_ops_and_quotes(self):
        res = self._run(mode="builder", spec={"filters": [{"column": "BLOQUE", "op": "contains", "value": "o'n"}]})
        self.assertEqual([r[1] for r in res["rows"]], ["O'Neil"])
        res = self._run(mode="builder", spec={"filters": [{"column": "FINCA", "op": "in", "value": "001, 003"}]})
        self.assertEqual(res["row_count"], 2)
        res = self._run(mode="builder", spec={"filters": [{"column": "TALLOS", "op": "is_null"}]})
        self.assertEqual(res["row_count"], 1)

    def test_builder_rejects_unknown_columns_and_bad_values(self):
        fields = [{"name": n, "type": t} for n, t in [("A", "number"), ("B", "text")]]
        with self.assertRaises(ExplorerError):
            build_sql({"group_by": ['A" ; DROP']}, fields)
        with self.assertRaises(ExplorerError):
            build_sql({"filters": [{"column": "A", "op": "eq", "value": "1 OR 1=1"}]}, fields)
        with self.assertRaises(ExplorerError):
            build_sql({"metrics": [{"func": "sum", "column": "B"}]}, fields)
        with self.assertRaises(ExplorerError):
            build_sql({"order_by": [{"column": "B"}], "group_by": ["A"]}, fields)

    def test_sql_mode_runs_select(self):
        res = self._run(mode="sql", sql="SELECT FINCA, sum(TALLOS) AS t FROM t GROUP BY 1 ORDER BY 1;")
        self.assertEqual(res["rows"], [["001", 30], ["002", 5]])

    def test_sql_mode_is_sandboxed(self):
        df = pd.DataFrame({"a": [1]})
        for sql in [
            "SELECT * FROM read_csv('requirements.txt')",
            "COPY t TO 'fuera.csv'",
            "SET lock_configuration = false",
            "SELECT 1; SELECT 2",
            "ATTACH 'otra.db'",
            "",
        ]:
            with self.subTest(sql=sql), self.assertRaises(ExplorerError):
                run_sql(df, sql)

    def test_rejects_non_dbf_and_missing_paths(self):
        with self.assertRaises(ExplorerError):
            dbf_explorer.get_schema(str(Path(self.tmp.name) / "datos.csv"))
        with self.assertRaises(ExplorerError):
            dbf_explorer.get_schema(str(Path(self.tmp.name) / "no_existe.dbf"))

    def test_export_excel_contains_result_and_query(self):
        content, name = dbf_explorer.export_excel({
            "ruta": self.path, "mode": "builder",
            "spec": {"group_by": ["FINCA"], "metrics": [{"func": "max", "column": "FECHA"}]},
        })
        self.assertEqual(name, "prueba_consulta.xlsx")
        sheets = pd.read_excel(io.BytesIO(content), sheet_name=None, dtype=str)
        self.assertEqual(list(sheets["Resultado"]["max_FECHA"]), ["2026-01-12", "2026-02-02"])
        self.assertIn("GROUP BY", sheets["Consulta"]["Consulta"][0])


if __name__ == "__main__":
    unittest.main()
