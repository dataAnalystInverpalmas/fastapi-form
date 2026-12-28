"""Asigna finca y bloque de programf a las siembras futuras de un modelo Tika."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from openpyxl import Workbook

from app.core.settings import settings
from app.services.etl.helpers import execute_query, validate_columns
from app.services.etl_jobs.compare_tika_produccion_generator import FLOWER_MAP, _parse_quantity
from app.services.utils.dbf_reader import normalize_path

logger = logging.getLogger(__name__)

ASIGNADO = "PROGRAMF"
SIN_PROGRAMA = "SIN_PROGRAMA"
CLAVE = ["semana", "variedad", "ciclo"]
CLAVE_TIKA = [*CLAVE, "finca_tika"]
CAMA = ["finca", "bloque", "nave", "tabla", "cama", "variedad", "semana"]
SIEMBRA = ["finca", "bloque", "flor", "variedad", "cosecha", "semana", "tsiembra", "sembrado"]
FINCAS = {"INVERPALMAS": "001", "PALERMO": "002"}
COLUMNAS_PTO = [
    "finca", "bloque", "flor", "nvari", "cosecha", "fecha", "matas", "edad", "tallos", "semanasiembra",
    "tsiembra", "sembrado", "matas_cosecha", "año", "mes", "semana", "aass",
]


def _texto(series: pd.Series) -> pd.Series:
    """Tika escribe los nombres con guion al piso y programf con espacios."""
    return series.astype(str).str.strip().str.upper().str.replace(r"[ _]+", "_", regex=True)


def _entero(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series, errors="coerce").fillna(0).astype(int)


def _leer_csv(path: Path) -> pd.DataFrame:
    return pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")


def repartir_enteros(total: int, pesos) -> list[int]:
    """Reparte un entero en proporcion a los pesos, conservando el total exacto."""
    pesos = np.asarray(pesos, dtype=float)
    exacto = total * pesos / pesos.sum()
    partes = np.floor(exacto).astype(int)
    orden = np.argsort(-(exacto - partes), kind="stable")
    partes[orden[: int(total - partes.sum())]] += 1
    return partes.tolist()


def _load_programf() -> pd.DataFrame:
    # Solo estado=1 es el programa vigente: estado 0 es la copia del programa
    # sin bloque y estado 2 queda por fuera por regla del negocio.
    rows = execute_query(
        "SELECT d.aass, p.variedad, p.ciclo, p.finca, p.bloque, p.temporada_obj, SUM(p.plantas) "
        "FROM programf p JOIN dates d ON d.fecha = p.fecha_siembra "
        "WHERE p.estado = 1 AND p.bloque > 0 AND p.plantas > 0 "
        "GROUP BY d.aass, p.variedad, p.ciclo, p.finca, p.bloque, p.temporada_obj"
    ) or []
    df = pd.DataFrame(rows, columns=[*CLAVE, "finca", "bloque", "cosecha", "plantas"])
    if df.empty:
        raise RuntimeError("programf no tiene siembras con estado=1 y bloque asignado.")
    df["variedad"] = _texto(df["variedad"])
    df["finca"] = _texto(df["finca"])
    for col in ("semana", "ciclo", "bloque", "plantas"):
        df[col] = df[col].astype(int)
    return df.groupby([*CLAVE, "finca", "bloque", "cosecha"], as_index=False)["plantas"].sum()


def asignar_siembras(siembras: pd.DataFrame, programf: pd.DataFrame) -> pd.DataFrame:
    """Reparte cada siembra Tika (CLAVE_TIKA + plantas) entre los bloques de programf.

    Finca y bloque siempre son los de programf. Cuando una clave tiene varios
    bloques se llenan primero los de la misma finca que propuso Tika, para
    partir lo menos posible; si los totales difieren, manda el total de Tika.
    """
    programa = {clave: grupo for clave, grupo in programf.groupby(CLAVE)}
    filas: list[dict[str, Any]] = []
    for clave, grupo in siembras.groupby(CLAVE, sort=True):
        base = dict(zip(CLAVE, clave))
        bloques = programa.get(clave)
        if bloques is None:
            for s in grupo.itertuples():
                filas.append({**base, "finca_tika": s.finca_tika, "finca": s.finca_tika, "bloque": 0, "cosecha": "",
                              "plantas": s.plantas, "asignacion": SIN_PROGRAMA})
            continue
        destinos = list(zip(bloques["finca"], bloques["bloque"], bloques["cosecha"]))
        cupo = repartir_enteros(int(grupo["plantas"].sum()), bloques["plantas"])
        pendiente = {s.finca_tika: int(s.plantas) for s in grupo.itertuples()}
        for misma_finca in (True, False):
            for finca_tika in pendiente:
                for i, (finca, bloque, cosecha) in enumerate(destinos):
                    if misma_finca and finca != finca_tika:
                        continue
                    plantas = min(pendiente[finca_tika], cupo[i])
                    if plantas <= 0:
                        continue
                    pendiente[finca_tika] -= plantas
                    cupo[i] -= plantas
                    filas.append({**base, "finca_tika": finca_tika, "finca": finca, "bloque": bloque,
                                  "cosecha": cosecha, "plantas": plantas, "asignacion": ASIGNADO})
    return pd.DataFrame(filas, columns=[*CLAVE_TIKA, "finca", "bloque", "cosecha", "plantas", "asignacion"])


def _claves(df: pd.DataFrame, semana: str, ciclo: str) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "semana": _entero(df[semana]),
            "variedad": _texto(df["Variedad"]),
            "ciclo": _entero(df[ciclo]),
            "finca_tika": _texto(df["Finca"]),
        },
        index=df.index,
    )


def _load_calendario() -> pd.DataFrame:
    rows = execute_query("SELECT aass, fecha, año, mes, semana FROM dates WHERE dia_semana = 1") or []
    df = pd.DataFrame(rows, columns=["aass", "fecha", "año", "mes", "semana"])
    df["fecha"] = pd.to_datetime(df["fecha"])
    for col in ("aass", "año", "mes", "semana"):
        df[col] = df[col].astype(int)
    return df.drop_duplicates("aass")


def _load_plane() -> pd.DataFrame:
    """Temporada y tipo de siembra de cada cama sembrada."""
    rows = execute_query(
        "SELECT p.finca, p.bloque, p.nave, p.tabla, p.cama, p.variedad, d.aass, p.temporada, p.tipo_siembra "
        "FROM plane p JOIN dates d ON d.fecha = p.fecha_siembra"
    ) or []
    df = pd.DataFrame(rows, columns=[*CAMA, "cosecha", "tsiembra"])
    return _normalizar_cama(df).drop_duplicates(CAMA)


def _normalizar_cama(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    for col in ("finca", "tabla", "variedad"):
        df[col] = _texto(df[col])
    for col in ("bloque", "nave", "cama", "semana"):
        df[col] = _entero(df[col])
    return df


def _load_proyeccion(carpeta: Path, semana_inicio: int) -> pd.DataFrame:
    frames = []
    for nombre in ("proy1.csv", "proy2.csv", "proy3.csv"):
        path = carpeta / nombre
        if not path.exists():
            logger.warning("No existe %s", path)
            continue
        df = _leer_csv(path)
        validate_columns(
            df,
            {"SemanaProducion", "Variedad", "Cantidad", "SemanaSiembra", "Finca", "Bloque", "Nave", "Tabla",
             "Cama", "Fiesta", "CantidadSembrada", "Flor", "CicloSiembra"},
            nombre,
        )
        frames.append(df[_entero(df["SemanaProducion"]) >= semana_inicio])
    df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    if df.empty:
        raise RuntimeError(f"No hay proyecciones desde la semana {semana_inicio} en {carpeta}.")
    df["aass"] = _entero(df["SemanaProducion"])
    df["tallos"] = _parse_quantity(df["Cantidad"]).round().astype(int)
    df["flor"] = _texto(df["Flor"]).map(FLOWER_MAP)
    if df["flor"].isna().any():
        raise ValueError(f"Flor desconocida en Tika: {df.loc[df['flor'].isna(), 'Flor'].unique().tolist()}")
    return df


def _siembras_actuales(proy: pd.DataFrame, plane: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Camas ya sembradas: finca/bloque de Tika, cosecha y tipo de siembra de plane."""
    df = proy.rename(
        columns={"Finca": "finca", "Bloque": "bloque", "Nave": "nave", "Tabla": "tabla", "Cama": "cama",
                 "Variedad": "variedad", "SemanaSiembra": "semana"}
    )
    df = _normalizar_cama(df).merge(plane, on=CAMA, how="left", indicator=True)
    sin_plane = df[df["_merge"] == "left_only"].drop_duplicates(CAMA)
    df["cosecha"] = df["cosecha"].where(df["_merge"] == "both", df["Fiesta"])
    # plane deja el tipo vacio en algunas camas
    df["tsiembra"] = df["tsiembra"].replace("", pd.NA).fillna("CONTINUA")
    df["matas"] = _parse_quantity(df["CantidadSembrada"]).round().astype(int)
    df["sembrado"] = True
    matas = df.drop_duplicates(CAMA).groupby(SIEMBRA, as_index=False)["matas"].sum()
    tallos = df.groupby([*SIEMBRA, "aass"], as_index=False)["tallos"].sum()
    control = pd.DataFrame({col: sin_plane[col] for col in ("semana", "variedad", "finca", "bloque")})
    control["plantas_tika"] = _parse_quantity(sin_plane["CantidadSembrada"]).astype(int)
    control["observacion"] = "CAMA_NO_ESTA_EN_PLANE"
    return tallos.merge(matas, on=SIEMBRA), control


def _siembras_futuras(proy: pd.DataFrame, asignacion: pd.DataFrame) -> pd.DataFrame:
    """Siembras futuras con programa: reparte los tallos segun las plantas de cada bloque."""
    asig = asignacion[asignacion["asignacion"] == ASIGNADO].copy()
    total = asig.groupby(CLAVE_TIKA)["plantas"].transform("sum")
    asig["hasta"] = asig.groupby(CLAVE_TIKA)["plantas"].cumsum() / total
    asig["desde"] = asig.groupby(CLAVE_TIKA)["hasta"].shift(fill_value=0.0)
    asig["tsiembra"] = np.where(asig["ciclo"] == 1, "1PICO", "CONTINUA")
    asig["sembrado"] = False

    df = _claves(proy, "SemanaSiembra", "CicloSiembra").join(proy[["aass", "tallos", "flor"]])
    df = df.merge(asig, on=CLAVE_TIKA)
    # Redondeo acumulado: las partes siempre suman los tallos de la fila original.
    df["tallos"] = (df["tallos"] * df["hasta"]).round().astype(int) - (df["tallos"] * df["desde"]).round().astype(int)
    flor = df.drop_duplicates(CLAVE_TIKA)[[*CLAVE_TIKA, "flor"]]
    matas = asig.merge(flor, on=CLAVE_TIKA).groupby(SIEMBRA, as_index=False)["plantas"].sum()
    tallos = df.groupby([*SIEMBRA, "aass"], as_index=False)["tallos"].sum()
    return tallos.merge(matas.rename(columns={"plantas": "matas"}), on=SIEMBRA)


def armar_presupuesto(tallos: pd.DataFrame, calendario: pd.DataFrame, semana_inicio: int) -> pd.DataFrame:
    """Lleva las siembras al formato del Pto: una fila por semana, con 0 tallos donde no hay produccion."""
    siembras = tallos.groupby([*SIEMBRA, "matas"], as_index=False)["aass"].max().rename(columns={"aass": "ultima"})
    siembras["matas_cosecha"] = siembras.groupby(["finca", "bloque", "cosecha", "sembrado"])["matas"].transform("sum")
    cal = calendario.set_index("aass")["fecha"]
    siembras["lunes_siembra"] = siembras["semana"].map(cal)
    inicio = siembras["semana"].clip(lower=semana_inicio).map(cal)
    fin = siembras["ultima"].map(cal)
    if siembras["lunes_siembra"].isna().any() or fin.isna().any():
        raise ValueError("Hay semanas de Tika que no estan en la tabla dates.")
    siembras["fecha"] = [pd.date_range(a, b, freq="7D") for a, b in zip(inicio, fin)]
    df = siembras.explode("fecha", ignore_index=True)
    df["fecha"] = pd.to_datetime(df["fecha"])
    df["edad"] = (df["fecha"] - df["lunes_siembra"]).dt.days // 7
    df = df.rename(columns={"semana": "semanasiembra"}).merge(calendario, on="fecha")
    df = df.merge(
        tallos.rename(columns={"semana": "semanasiembra"}).drop(columns="matas"),
        on=["finca", "bloque", "flor", "variedad", "cosecha", "semanasiembra", "tsiembra", "sembrado", "aass"],
        how="left",
    )
    df["tallos"] = df["tallos"].fillna(0).astype(int)
    df["finca"] = df["finca"].map(FINCAS)
    if df["finca"].isna().any():
        raise ValueError("Hay fincas distintas de INVERPALMAS y PALERMO.")
    df = df.rename(columns={"variedad": "nvari"})
    return df.sort_values(
        ["finca", "bloque", "flor", "nvari", "cosecha", "semanasiembra", "tsiembra", "fecha"]
    )[COLUMNAS_PTO]


def _control(
    siembras: pd.DataFrame, programf: pd.DataFrame, futuras: pd.DataFrame
) -> pd.DataFrame:
    """Claves Tika sin programa (quedan por fuera del Excel) o con plantas distintas a programf."""
    tika = siembras.groupby(CLAVE)["plantas"].sum().rename("plantas_tika")
    prog = programf.groupby(CLAVE)["plantas"].sum().rename("plantas_programf")
    tallos = _claves(futuras, "SemanaSiembra", "CicloSiembra").join(futuras["tallos"]).groupby(CLAVE)["tallos"].sum()
    df = tika.to_frame().join(prog).join(tallos).reset_index()
    df["observacion"] = np.where(df["plantas_programf"].isna(), SIN_PROGRAMA, "PLANTAS_DISTINTAS")
    df = df[df["plantas_tika"] != df["plantas_programf"].fillna(-1)].copy()
    return df.fillna({"plantas_programf": 0, "tallos": 0}).astype({"plantas_programf": int, "tallos": int})


def _escribir_excel(df: pd.DataFrame, path: Path) -> None:
    # write_only: son mas de 100 mil filas y el archivo de referencia no lleva formato.
    wb = Workbook(write_only=True)
    ws = wb.create_sheet("Sheet1")
    ws.append(list(df.columns))
    columnas = [df[c].dt.to_pydatetime() if c == "fecha" else df[c].tolist() for c in df.columns]
    for fila in zip(*columnas):
        ws.append(fila)
    wb.save(path)


def generate_asignar_bloques_tika(params: dict[str, Any] | None = None) -> str:
    """Genera 'Pto <año> modelo <modelo>.xlsx' con el formato de 'Pto 2027 v1.xlsx'.

    Las siembras futuras toman finca, bloque y cosecha de programf (estado=1).
    Las que no estan en programf no entran al Excel: van al archivo de control.
    """
    params = params or {}
    modelo = int(params.get("modelo_tika") or settings.ASIGNAR_BLOQUES_TIKA_MODELO)
    semana_inicio = int(params.get("semana_inicio") or settings.ASIGNAR_BLOQUES_TIKA_SEMANA_INICIO)
    carpeta = Path(normalize_path(settings.ASIGNAR_BLOQUES_TIKA_DIR)) / str(modelo)
    path_esquejes = carpeta / "esquejes_futuros.csv"
    if not path_esquejes.exists():
        raise FileNotFoundError(f"No existe esquejes_futuros.csv para el modelo Tika {modelo}: {path_esquejes}")

    esquejes = _leer_csv(path_esquejes)
    validate_columns(esquejes, {"Variedad", "Finca", "Ciclo", "Cantidad", "Semana"}, path_esquejes.name)
    siembras = _claves(esquejes, "Semana", "Ciclo").assign(
        plantas=_parse_quantity(esquejes["Cantidad"]).round().astype(int)
    )
    if siembras.duplicated(CLAVE_TIKA).any():
        raise ValueError("esquejes_futuros.csv trae siembras repetidas (semana, variedad, ciclo y finca).")
    programf = _load_programf()
    asignacion = asignar_siembras(siembras, programf)

    proy = _load_proyeccion(carpeta, semana_inicio)
    es_futura = proy["Bloque"].str.strip() == ""
    futuras = proy[es_futura]
    actuales, control_camas = _siembras_actuales(proy[~es_futura], _load_plane())
    tallos = pd.concat([actuales, _siembras_futuras(futuras, asignacion)], ignore_index=True)
    pto = armar_presupuesto(tallos, _load_calendario(), semana_inicio)
    control = _control(siembras, programf, futuras)

    sin_programa = int(control.loc[control["observacion"] == SIN_PROGRAMA, "tallos"].sum())
    if int(pto["tallos"].sum()) + sin_programa != int(proy["tallos"].sum()):
        raise ValueError(
            f"Los tallos no cuadran: Excel {pto['tallos'].sum()} + sin programa {sin_programa} "
            f"!= Tika {proy['tallos'].sum()}"
        )

    nombre = f"Pto {2000 + semana_inicio // 100} modelo {modelo}"
    output = carpeta / f"{nombre}.xlsx"
    _escribir_excel(pto, output)
    pd.concat([control, control_camas], ignore_index=True).to_csv(
        carpeta / f"{nombre} - control.csv", index=False, encoding="utf-8-sig"
    )
    return str(output)


__all__ = ["generate_asignar_bloques_tika"]
