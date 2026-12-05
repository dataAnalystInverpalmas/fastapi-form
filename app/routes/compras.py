"""Endpoints de Compras: insumos para la macro RecuperarDatosInsumos (solo lectura).

Los endpoints son `def` (no async) a proposito: FastAPI los corre en el
threadpool, asi la lectura de los DBF por la red no bloquea el event loop.
"""
from __future__ import annotations

import logging
import secrets
import time

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.services.compras.insumos import (
    ComprasDbfNoDisponible,
    a_tsv,
    encontrar_carpeta,
    hora_servidor,
    obtener_insumos,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/compras", tags=["compras"])


class _InsumosSecrets(BaseSettings):
    """API key fuera de Settings a proposito: /config muestra todos los campos
    de Settings sin autenticacion, y ahi la clave quedaria a la vista."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    INSUMOS_API_KEY: str = ""


def verificar_api_key(x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> None:
    esperada = _InsumosSecrets().INSUMOS_API_KEY.strip()
    if not esperada:
        return
    if not x_api_key or not secrets.compare_digest(x_api_key.strip(), esperada):
        raise HTTPException(status_code=401, detail="API key invalida o ausente (header X-API-Key).")


def _consultar(formato: str):
    inicio = time.perf_counter()
    try:
        carpeta, filas = obtener_insumos()
    except ComprasDbfNoDisponible as exc:
        logger.warning("Insumos compras (%s): sin datos. %s", formato, exc)
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    logger.info(
        "Insumos compras (%s): carpeta=%s filas=%d duracion=%.2fs",
        formato,
        carpeta.configurada,
        len(filas),
        time.perf_counter() - inicio,
    )
    return carpeta, filas


@router.get("/salud")
def salud():
    try:
        carpeta = encontrar_carpeta()
    except ComprasDbfNoDisponible as exc:
        return JSONResponse(
            status_code=503,
            content={"estado": "sin_archivos", "detalle": str(exc), "hora_servidor": hora_servidor()},
        )
    return {
        "estado": "ok",
        "carpeta": carpeta.configurada,
        "carpeta_runtime": carpeta.runtime,
        "hora_servidor": hora_servidor(),
    }


@router.get("/insumos", dependencies=[Depends(verificar_api_key)])
def insumos():
    carpeta, filas = _consultar("json")
    return {
        "origen": carpeta.configurada,
        "generado": hora_servidor(),
        "total": len(filas),
        "datos": filas,
    }


@router.get("/insumos.tsv", dependencies=[Depends(verificar_api_key)])
def insumos_tsv():
    _carpeta, filas = _consultar("tsv")
    return PlainTextResponse(a_tsv(filas), media_type="text/tab-separated-values; charset=utf-8")
