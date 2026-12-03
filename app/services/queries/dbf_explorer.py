"""Explorador de DBF: filtrar, agrupar y consultar con SQL sobre el archivo completo.

El DBF se lee una vez a un DataFrame (cacheado por ruta + fecha de modificacion)
y se consulta con DuckDB en memoria. Hay dos formas de consultar:

- Constructor visual (`build_sql`): filtros, agrupacion y metricas elegidos en la
  UI. Las columnas se validan contra las del DBF (lista blanca) y se citan; los
  valores se convierten al tipo de la columna y se escapan como literales.
- SQL libre (`run_sql`): una sola sentencia SELECT/WITH sobre la tabla `t`.

En ambos casos DuckDB corre aislado: sin acceso a archivos ni red
(`enable_external_access=false`, configuracion bloqueada), solo ve la tabla `t`
y la consulta se interrumpe si pasa de QUERY_TIMEOUT_SECONDS.
"""
from __future__ import annotations

import io
import json
import os
import threading
from collections import OrderedDict
from datetime import date
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd

from app.services.utils.dbf_reader import _open_dbf_table, normalize_path

TABLE_NAME = "t"
DEFAULT_LIMIT = 1000
MAX_LIMIT = 50_000
QUERY_TIMEOUT_SECONDS = 60
_CACHE_SIZE = 3

# Tipo de dato dbfread (field.type) -> tipo logico para la UI.
_DBF_KIND = {
    "N": "number", "F": "number", "I": "number", "B": "number", "Y": "number", "O": "number",
    "D": "date", "T": "datetime", "@": "datetime",
    "L": "bool",
}

FILTER_OPS = {
    "eq", "ne", "gt", "gte", "lt", "lte", "between",
    "contains", "not_contains", "starts", "in", "not_in", "is_null", "not_null",
}
METRIC_FUNCS = {"count", "count_distinct", "sum", "avg", "min", "max"}
_NUMERIC_ONLY = {"sum", "avg"}


class ExplorerError(ValueError):
    """Error de uso (ruta, consulta o parametros invalidos): se devuelve como 400."""


# ---------------------------------------------------------------- carga + cache

_cache: "OrderedDict[tuple, tuple[pd.DataFrame, list[dict[str, str]]]]" = OrderedDict()
_cache_lock = threading.Lock()


def _resolve_dbf(ruta: str) -> str:
    ruta = (ruta or "").strip()
    if not ruta:
        raise ExplorerError("Indique la ruta del archivo DBF.")
    if Path(ruta.replace("\\", "/")).suffix.lower() != ".dbf":
        raise ExplorerError("Solo se pueden explorar archivos .dbf.")
    resolved = normalize_path(ruta)
    if not os.path.exists(resolved):
        raise ExplorerError(
            f"El archivo no existe o no es accesible: {resolved}. "
            "Verifique la ruta y la conexion de red."
        )
    return resolved


def _read_dbf(resolved: str) -> tuple[pd.DataFrame, list[dict[str, str]]]:
    table, _ = _open_dbf_table(resolved)
    fields = [
        {"name": f.name, "type": _DBF_KIND.get(f.type, "text"), "dbf_type": f.type}
        for f in table.fields
    ]
    df = pd.DataFrame(iter(table), columns=[f["name"] for f in fields])
    for field in fields:
        col = field["name"]
        if field["type"] in ("date", "datetime"):
            df[col] = pd.to_datetime(df[col], errors="coerce")
        elif field["type"] == "number":
            df[col] = pd.to_numeric(df[col], errors="coerce")
        elif field["type"] == "bool":
            df[col] = df[col].astype("boolean")
        elif field["type"] == "text":
            df[col] = df[col].astype("string")
    return df, fields


def load_dbf(ruta: str) -> tuple[pd.DataFrame, list[dict[str, str]]]:
    """Devuelve (DataFrame, campos) del DBF, reutilizando la cache si no cambio."""
    resolved = _resolve_dbf(ruta)
    stat = os.stat(resolved)
    key = (os.path.normcase(resolved), stat.st_mtime_ns, stat.st_size)
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    try:
        loaded = _read_dbf(resolved)
    except Exception as exc:
        raise ExplorerError(f"No se pudo leer el DBF: {exc}") from exc
    with _cache_lock:
        # Descarta versiones anteriores del mismo archivo.
        for old in [k for k in _cache if k[0] == key[0]]:
            del _cache[old]
        _cache[key] = loaded
        while len(_cache) > _CACHE_SIZE:
            _cache.popitem(last=False)
    return loaded


def get_schema(ruta: str) -> dict[str, Any]:
    df, fields = load_dbf(ruta)
    return {"fields": fields, "total_records": int(len(df)), "table": TABLE_NAME}


# ------------------------------------------------------- constructor visual -> SQL

def quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _quote_str(value: Any) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _literal(value: Any, kind: str) -> str:
    """Convierte un valor de la UI en literal SQL del tipo de la columna."""
    if value is None or (isinstance(value, str) and value.strip() == ""):
        raise ExplorerError("Falta el valor de un filtro.")
    if kind == "number":
        try:
            num = float(str(value).strip().replace(",", "."))
        except ValueError:
            raise ExplorerError(f"'{value}' no es un numero valido.") from None
        if num != num or num in (float("inf"), float("-inf")):
            raise ExplorerError(f"'{value}' no es un numero valido.")
        return repr(int(num)) if num.is_integer() else repr(num)
    if kind in ("date", "datetime"):
        try:
            parsed = date.fromisoformat(str(value).strip()[:10])
        except ValueError:
            raise ExplorerError(f"'{value}' no es una fecha valida (AAAA-MM-DD).") from None
        return f"DATE '{parsed.isoformat()}'"
    if kind == "bool":
        text = str(value).strip().lower()
        if text in ("true", "1", "si", "sí", "t", "verdadero"):
            return "TRUE"
        if text in ("false", "0", "no", "f", "falso"):
            return "FALSE"
        raise ExplorerError(f"'{value}' no es un valor logico (si/no).")
    return _quote_str(value)


def _as_list(value: Any) -> list[Any]:
    if isinstance(value, (list, tuple)):
        items = list(value)
    else:
        items = str(value or "").split(",")
    items = [v.strip() if isinstance(v, str) else v for v in items]
    return [v for v in items if v not in ("", None)]


def _filter_sql(flt: dict[str, Any], kinds: dict[str, str]) -> str:
    col = flt.get("column")
    op = flt.get("op")
    if col not in kinds:
        raise ExplorerError(f"Columna desconocida en filtro: {col}")
    if op not in FILTER_OPS:
        raise ExplorerError(f"Operador de filtro no valido: {op}")
    kind = kinds[col]
    c = quote_ident(col)
    value = flt.get("value")

    if op == "is_null":
        return f"{c} IS NULL" if kind != "text" else f"({c} IS NULL OR trim({c}) = '')"
    if op == "not_null":
        return f"{c} IS NOT NULL" if kind != "text" else f"({c} IS NOT NULL AND trim({c}) <> '')"
    if op in ("contains", "not_contains", "starts"):
        needle = _quote_str(str(value or "").lower())
        if not str(value or ""):
            raise ExplorerError("Falta el valor de un filtro.")
        hay = f"lower(CAST({c} AS VARCHAR))"
        if op == "starts":
            return f"starts_with({hay}, {needle})"
        expr = f"contains({hay}, {needle})"
        return expr if op == "contains" else f"NOT coalesce({expr}, FALSE)"
    if op in ("in", "not_in"):
        items = _as_list(value)
        if not items:
            raise ExplorerError("Falta la lista de valores de un filtro.")
        lits = ", ".join(_literal(v, kind) for v in items)
        return f"{c} {'NOT IN' if op == 'not_in' else 'IN'} ({lits})"
    if op == "between":
        lo, hi = (list(value) + [None, None])[:2] if isinstance(value, (list, tuple)) else (None, None)
        return f"{c} BETWEEN {_literal(lo, kind)} AND {_literal(hi, kind)}"
    sym = {"eq": "=", "ne": "<>", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}[op]
    return f"{c} {sym} {_literal(value, kind)}"


def _metric_alias(func: str, column: str | None) -> str:
    return f"{func}_{column}" if column else "conteo"


def build_sql(spec: dict[str, Any], fields: list[dict[str, str]]) -> str:
    """Arma el SELECT del constructor visual. Toda columna se valida contra `fields`."""
    kinds = {f["name"]: f["type"] for f in fields}
    spec = spec or {}

    group_by = [c for c in spec.get("group_by") or []]
    for col in group_by:
        if col not in kinds:
            raise ExplorerError(f"Columna desconocida en agrupacion: {col}")

    metrics_sql: list[str] = []
    aliases: list[str] = []
    for metric in spec.get("metrics") or []:
        func = metric.get("func")
        col = metric.get("column") or None
        if func not in METRIC_FUNCS:
            raise ExplorerError(f"Funcion no valida: {func}")
        if col is not None and col not in kinds:
            raise ExplorerError(f"Columna desconocida en metrica: {col}")
        if col is None and func != "count":
            raise ExplorerError(f"La funcion {func} necesita una columna.")
        if func in _NUMERIC_ONLY and kinds[col] != "number":
            raise ExplorerError(f"{func} solo aplica a columnas numericas ({col} no lo es).")
        alias = _metric_alias(func, col)
        if alias in aliases:
            continue
        aliases.append(alias)
        if func == "count":
            expr = f"count({quote_ident(col)})" if col else "count(*)"
        elif func == "count_distinct":
            expr = f"count(DISTINCT {quote_ident(col)})"
        else:
            expr = f"{func}({quote_ident(col)})"
            if func == "avg":
                expr = f"round({expr}, 4)"
        metrics_sql.append(f"{expr} AS {quote_ident(alias)}")

    aggregated = bool(group_by or metrics_sql)
    if aggregated:
        select_cols = [quote_ident(c) for c in group_by] + metrics_sql
        output_cols = group_by + aliases
    else:
        columns = [c for c in spec.get("columns") or [] if c]
        for col in columns:
            if col not in kinds:
                raise ExplorerError(f"Columna desconocida: {col}")
        select_cols = [quote_ident(c) for c in columns] or ["*"]
        output_cols = columns or list(kinds)

    sql = f"SELECT {', '.join(select_cols)}\nFROM {TABLE_NAME}"
    where = [_filter_sql(f, kinds) for f in spec.get("filters") or []]
    if where:
        sql += "\nWHERE " + "\n  AND ".join(where)
    if group_by:
        sql += "\nGROUP BY " + ", ".join(quote_ident(c) for c in group_by)

    order_parts = []
    for order in spec.get("order_by") or []:
        col = order.get("column")
        if col not in output_cols:
            raise ExplorerError(f"No se puede ordenar por {col}: no esta en el resultado.")
        direction = "DESC" if str(order.get("dir", "asc")).lower() == "desc" else "ASC"
        order_parts.append(f"{quote_ident(col)} {direction}")
    if not order_parts and group_by:
        order_parts = [quote_ident(c) for c in group_by]
    if order_parts:
        sql += "\nORDER BY " + ", ".join(order_parts)
    return sql


# ------------------------------------------------------------- ejecucion aislada

def _validate_sql(con: duckdb.DuckDBPyConnection, sql: str) -> str:
    sql = (sql or "").strip().rstrip(";").strip()
    if not sql:
        raise ExplorerError("Escriba una consulta SQL.")
    try:
        statements = con.extract_statements(sql)
    except duckdb.Error as exc:
        raise ExplorerError(f"Error de sintaxis SQL: {exc}") from exc
    if len(statements) != 1:
        raise ExplorerError("Escriba una sola consulta (sin varias sentencias separadas por ';').")
    if statements[0].type != duckdb.StatementType.SELECT:
        raise ExplorerError("Solo se permiten consultas de lectura (SELECT o WITH ... SELECT).")
    return sql


def _sandbox(df: pd.DataFrame) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(database=":memory:")
    con.execute("SET enable_external_access = false")
    con.execute("SET autoinstall_known_extensions = false")
    con.execute("SET autoload_known_extensions = false")
    con.execute("SET threads = 2")
    con.execute("SET memory_limit = '1GB'")
    con.register(TABLE_NAME, df)
    con.execute("SET lock_configuration = true")
    return con


def run_sql(df: pd.DataFrame, sql: str, limit: int | None = DEFAULT_LIMIT) -> dict[str, Any]:
    """Ejecuta una consulta de lectura sobre `t` y devuelve hasta `limit` filas."""
    limit = max(1, min(int(limit or DEFAULT_LIMIT), MAX_LIMIT))
    con = _sandbox(df)
    timer = threading.Timer(QUERY_TIMEOUT_SECONDS, con.interrupt)
    try:
        sql = _validate_sql(con, sql)
        timer.start()
        try:
            rel = con.sql(sql)
            result = rel.limit(limit + 1).df()
        except duckdb.InterruptException:
            raise ExplorerError(
                f"La consulta supero {QUERY_TIMEOUT_SECONDS} s y se cancelo."
            ) from None
        except duckdb.Error as exc:
            raise ExplorerError(f"Error en la consulta: {exc}") from exc
    finally:
        timer.cancel()
        con.close()

    truncated = len(result) > limit
    if truncated:
        result = result.iloc[:limit]
    payload = _to_payload(result)
    payload.update({"sql": sql, "truncated": truncated, "limit": limit})
    return payload


def _clean_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Fechas a texto (sin hora si es medianoche) para JSON y Excel."""
    out = df.copy()
    for col in out.columns:
        series = out[col]
        if pd.api.types.is_datetime64_any_dtype(series):
            if getattr(series.dt, "tz", None) is not None:
                series = series.dt.tz_localize(None)
            only_dates = (series.dropna() == series.dropna().dt.normalize()).all()
            fmt = "%Y-%m-%d" if only_dates else "%Y-%m-%d %H:%M:%S"
            out[col] = series.dt.strftime(fmt).astype(object).where(series.notna(), None)
    return out


def _to_payload(df: pd.DataFrame) -> dict[str, Any]:
    clean = _clean_frame(df)
    data = json.loads(clean.to_json(orient="split", index=False, date_format="iso", default_handler=str))
    kinds = []
    for col in df.columns:
        series = df[col]
        if pd.api.types.is_bool_dtype(series):
            kinds.append("bool")
        elif pd.api.types.is_numeric_dtype(series):
            kinds.append("number")
        elif pd.api.types.is_datetime64_any_dtype(series):
            kinds.append("date")
        else:
            kinds.append("text")
    return {
        "columns": [str(c) for c in data["columns"]],
        "column_types": kinds,
        "rows": data["data"],
        "row_count": len(data["data"]),
    }


# ------------------------------------------------------------- punto de entrada

def execute(request: dict[str, Any], limit: int | None = None) -> dict[str, Any]:
    """Resuelve una peticion del explorador: {ruta, mode: builder|sql, spec|sql, limit}."""
    df, fields = load_dbf(request.get("ruta", ""))
    mode = request.get("mode", "builder")
    if mode == "builder":
        sql = build_sql(request.get("spec") or {}, fields)
    elif mode == "sql":
        sql = request.get("sql", "")
    else:
        raise ExplorerError(f"Modo de consulta no valido: {mode}")
    result = run_sql(df, sql, limit if limit is not None else request.get("limit"))
    result["total_records"] = int(len(df))
    return result


def export_excel(request: dict[str, Any]) -> tuple[bytes, str]:
    """Ejecuta la consulta (hasta MAX_LIMIT filas) y la devuelve como .xlsx."""
    result = execute(request, limit=MAX_LIMIT)
    frame = pd.DataFrame(result["rows"], columns=result["columns"])
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        frame.to_excel(writer, sheet_name="Resultado", index=False)
        pd.DataFrame({"Consulta": [result["sql"]], "Archivo": [request.get("ruta", "")]}).to_excel(
            writer, sheet_name="Consulta", index=False
        )
    stem = Path(str(request.get("ruta", "consulta")).replace("\\", "/")).stem or "consulta"
    return buffer.getvalue(), f"{stem}_consulta.xlsx"
