"""Consolida el presupuesto de clavel (modelo Tika) y el de rosas en un solo Excel."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd

from app.core.settings import settings
from app.services.etl.helpers import validate_columns
from app.services.etl_jobs.asignar_bloques_tika_generator import _escribir_excel, _load_calendario
from app.services.utils.dbf_reader import normalize_path

COLUMNAS = [
    "finca", "flor", "bloque", "nvari", "cosecha", "fecha", "semana_de_siembra", "sembrado", "matas", "tallos",
    "año", "mes", "semana", "aass",
]
CLAVE_ROSAS = ["bloque", "flor", "nvari", "sem"]


def _resumen_rosas(path: Path, anio: int) -> pd.DataFrame:
    """Hoja 'ROSAS <año>' (una columna por semana) llevada a una fila por semana."""
    hoja = pd.read_excel(path, sheet_name=f"ROSAS {anio}", header=None)
    fila = next((i for i, valores in hoja.iterrows() if {"FLOR", "VARIEDAD", "BLQ"} <= set(valores)), None)
    if fila is None:
        raise ValueError(f"La hoja 'ROSAS {anio}' no tiene los encabezados FLOR, VARIEDAD y BLQ.")
    titulos = hoja.loc[fila].tolist()
    inicio = titulos.index("BLQ") + 1
    semanas = {
        i: int(t) for i, t in enumerate(titulos) if i >= inicio and isinstance(t, (int, float)) and 1 <= t <= 53
    }
    datos = hoja.loc[fila + 1:]
    datos = datos[datos[titulos.index("FLOR")].isin(["ROS", "ROC"])]
    df = datos.rename(
        columns={titulos.index("BLQ"): "bloque", titulos.index("FLOR"): "flor", titulos.index("VARIEDAD"): "nvari"}
    ).melt(["bloque", "flor", "nvari"], list(semanas), "sem", "resumen")
    df["sem"] = df["sem"].map(semanas).astype(int)
    df["bloque"] = df["bloque"].astype(int)
    df["resumen"] = pd.to_numeric(df["resumen"], errors="coerce").fillna(0.0)
    return df


def _load_rosas(path: Path, anio: int, calendario: pd.DataFrame) -> pd.DataFrame:
    df = pd.read_excel(path, sheet_name="tabla")
    validate_columns(df, {*CLAVE_ROSAS, "tallos", "matas"}, f"{path.name} (tabla)")
    df["sem"] = df["sem"].astype(int)
    if df.duplicated(CLAVE_ROSAS).any():
        raise ValueError("La hoja 'tabla' de rosas trae semanas repetidas para un mismo bloque y variedad.")

    # 'tabla' se actualiza a mano desde 'ROSAS <año>': si se olvida, se detiene
    # aqui en vez de consolidar un presupuesto viejo. 1 tallo de tolerancia por redondeo.
    cruce = df.merge(_resumen_rosas(path, anio), on=CLAVE_ROSAS, how="outer")
    dif = (cruce["tallos"].fillna(0) - cruce["resumen"].fillna(0)).abs()
    if (dif > 1).any():
        raise ValueError(
            f"La hoja 'tabla' de rosas no esta actualizada: suma {df['tallos'].sum():,.0f} tallos y "
            f"'ROSAS {anio}' suma {cruce['resumen'].sum():,.0f}. Actualizala, guarda y vuelve a correr."
        )

    df = df[df["tallos"] > 0].copy()
    df["aass"] = (anio % 100) * 100 + df["sem"]
    df = df.merge(calendario, on="aass", how="left")
    if df["fecha"].isna().any():
        raise ValueError(f"Rosas trae tallos en semanas que no existen en {anio}.")
    # Rosas no tiene cosecha ni semana de siembra; misma convencion de los consolidados anteriores.
    return df.assign(finca="001", cosecha=None, semana_de_siembra=0, sembrado=True)[COLUMNAS]


def _load_clavel(path: Path) -> pd.DataFrame:
    df = pd.read_excel(path, dtype={"finca": str}).rename(columns={"semanasiembra": "semana_de_siembra"})
    validate_columns(df, set(COLUMNAS), path.name)
    return df.loc[df["tallos"] > 0, COLUMNAS]


def generate_consolidar_pto(params: dict[str, Any] | None = None) -> str:
    """Une 'Pto <año> modelo <modelo>.xlsx' (clavel) con el Excel de produccion de rosas."""
    params = params or {}
    anio = int(params.get("anio") or settings.CONSOLIDAR_PTO_ANIO)
    modelo = int(params.get("modelo_tika") or settings.ASIGNAR_BLOQUES_TIKA_MODELO)
    path_clavel = (
        Path(normalize_path(settings.ASIGNAR_BLOQUES_TIKA_DIR)) / str(modelo) / f"Pto {anio} modelo {modelo}.xlsx"
    )
    path_rosas = Path(normalize_path(settings.CONSOLIDAR_PTO_ROSAS_PATH))
    if not path_clavel.exists():
        raise FileNotFoundError(
            f"No existe {path_clavel}. Corre primero 'Asignar Finca y Bloque a Siembras Tika' para el modelo {modelo}."
        )
    if not path_rosas.exists():
        raise FileNotFoundError(f"No existe el archivo de rosas: {path_rosas}")

    rosas = _load_rosas(path_rosas, anio, _load_calendario())
    df = pd.concat([_load_clavel(path_clavel), rosas], ignore_index=True)
    df["cosecha"] = df["cosecha"].astype(object).where(df["cosecha"].notna(), None)
    output = Path(normalize_path(settings.CONSOLIDAR_PTO_OUTPUT_PATH))
    _escribir_excel(df, output)
    return str(output)


__all__ = ["generate_consolidar_pto"]
