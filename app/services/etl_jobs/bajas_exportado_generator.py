from __future__ import annotations

from pathlib import Path

import pandas as pd

from app.core.settings import settings
from app.services.utils.date_service import get_bogota_now
from app.services.utils.dbf_reader import normalize_path
from app.services.etl.helpers import (
    create_date_table,
    create_month_period_table,
    read_dbf,
    read_many_dbf,
    safe_int_series,
    validate_columns,
)


def _to_nullable_int(df: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    for col in columns:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce").round().astype("Int64")
    return df


def _resolve_date_end(configured: str | None) -> str:
    """Fecha final del calendario: la configurada, o el domingo de la semana actual."""
    if configured and str(configured).strip():
        return str(configured).strip()
    today = pd.Timestamp(get_bogota_now().date())
    sunday = today + pd.Timedelta(days=6 - today.weekday())
    return sunday.strftime("%Y-%m-%d")


def generate_bajas_exportado_reports() -> str:
    date_end = _resolve_date_end(settings.BAJAS_EXPORTADO_DATE_END)
    date_dim = create_date_table(settings.BAJAS_EXPORTADO_DATE_START, date_end)
    date_dim_month = create_month_period_table(date_dim)
    date_dim = date_dim[["año", "mes", "fecha", "semana"]]

    df_exp = read_dbf(settings.BAJAS_EXPORTADO_EXPORTADO_PATH)
    if df_exp.empty:
        raise RuntimeError("El archivo exportado.dbf no contiene datos.")

    validate_columns(df_exp, {"ano", "mes", "flor", "expble"}, "exportado.dbf")

    df_exp["periodo"] = (
        safe_int_series(df_exp["ano"]).astype(int).astype(str).str.zfill(4)
        + safe_int_series(df_exp["mes"]).astype(int).astype(str).str.zfill(2)
    )
    df_exp["flor"] = df_exp["flor"].astype(str).str.strip()
    df_exp["expble"] = safe_int_series(df_exp["expble"])

    docu_files = [
        f"docu{year}.dbf"
        for year in range(settings.BAJAS_EXPORTADO_DOCU_YEAR_START, settings.BAJAS_EXPORTADO_DOCU_YEAR_END + 1)
    ]
    df_docu = read_many_dbf(settings.BAJAS_EXPORTADO_DOCU_DIR, docu_files)
    if df_docu.empty:
        raise RuntimeError("No se encontraron datos en archivos docuYYYY.dbf.")

    validate_columns(
        df_docu,
        {"fecha", "tipo", "flor", "grado1", "grado2", "causa", "variedad", "ramos", "tallos"},
        "docu*.dbf",
    )

    df_docu["fecha"] = pd.to_datetime(df_docu["fecha"], errors="coerce")
    df_docu = df_docu[df_docu["fecha"].notna()].copy()

    cond_tipo001_filtrado = (
        (df_docu["tipo"].astype(str).str.strip() == settings.BAJAS_EXPORTADO_TIPO_FILTRADO)
        & (df_docu["grado1"].astype(str).str.strip() != settings.BAJAS_EXPORTADO_GRADO_NAL)
        & (df_docu["grado2"].astype(str).str.strip() == settings.BAJAS_EXPORTADO_GRADO_NAL)
    )
    cond_tipo010_todos = (
        (df_docu["tipo"].astype(str).str.strip() == settings.BAJAS_EXPORTADO_TIPO_TODOS)
        & (df_docu["grado2"].astype(str).str.strip() == settings.BAJAS_EXPORTADO_GRADO_NAL)
    )
    cond_flores = df_docu["flor"].astype(str).str.strip().isin(settings.BAJAS_EXPORTADO_FLOR_FILTER)
    mask = (cond_tipo001_filtrado | cond_tipo010_todos) & cond_flores

    df_filtered = df_docu.loc[mask].copy()
    if df_filtered.empty:
        raise RuntimeError("El filtro no produjo datos para bajas.")

    df_filtered["ramos"] = safe_int_series(df_filtered["ramos"])
    df_filtered["tallos"] = safe_int_series(df_filtered["tallos"])
    df_filtered["ttallos"] = df_filtered["ramos"] * df_filtered["tallos"]

    df_filtered = pd.merge(df_filtered, date_dim, on="fecha", how="left")

    df_jl = (
        df_filtered.groupby(
            ["tipo", "flor", "variedad", "grado1", "grado2", "causa", "fecha", "año", "mes", "semana"],
            dropna=False,
        )["ttallos"]
        .sum()
        .reset_index()
    )

    df_monthly = (
        df_filtered.groupby(["flor", "año", "mes"], dropna=False)["ttallos"]
        .sum()
        .reset_index()
    )
    df_monthly["periodo"] = (
        safe_int_series(df_monthly["año"]).astype(int).astype(str).str.zfill(4)
        + safe_int_series(df_monthly["mes"]).astype(int).astype(str).str.zfill(2)
    )

    df_bajas = (
        df_monthly.groupby(["flor", "periodo"], dropna=False)["ttallos"]
        .sum()
        .reset_index()
        .rename(columns={"ttallos": "bajas"})
    )

    df_exp_grouped = (
        df_exp.groupby(["periodo", "flor"], dropna=False)["expble"]
        .sum()
        .reset_index()
    )

    df_end = pd.merge(df_exp_grouped, df_bajas, how="left", on=["flor", "periodo"])

    df_export = pd.merge(df_end, date_dim_month[["periodo", "fecha"]], how="left", on="periodo")
    # Extraer año y mes del campo periodo
    df_export["año"] = df_export["periodo"].astype(str).str[:4]
    df_export["mes"] = df_export["periodo"].astype(str).str[4:6]
    df_export["porc_bajas"] = df_export["bajas"] / df_export["expble"]

    # Los conteos y las claves de calendario son enteros: en el DBF vienen como
    # numéricos (float) y el merge left con date_dim deja NaN, lo que pandas
    # exporta como "2024.0". Int64 (nullable) los escribe sin decimales y deja
    # vacías las celdas sin dato.
    df_jl = _to_nullable_int(df_jl, ["año", "mes", "semana", "ttallos"])
    df_export = _to_nullable_int(df_export, ["expble", "bajas"])

    output_dir = Path(normalize_path(settings.EXCEL_OUTPUT_DIR))
    output_dir.mkdir(parents=True, exist_ok=True)

    output_summary = output_dir / "bajas_por_mes.csv"
    output_detail = output_dir / "bajas_desde_2010.csv"

    df_export.to_csv(output_summary, index=False)
    df_jl.to_csv(output_detail, index=False)

    return f"{output_summary};{output_detail}"
