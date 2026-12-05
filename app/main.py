from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger
from apscheduler.triggers.cron import CronTrigger
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

from app.core.settings import settings
from app.routes.api import router as api_router
from app.routes.compras import router as compras_router
from app.routes.config import router as config_router
from app.routes.data_science import router as data_science_router
from app.services.etl.runner import bootstrap_jobs, start_job
from app.services.etl.repository import count_running_jobs, fail_all_stale_runs
from app.services.utils.network_health import check_all_shares
from app.services.utils.pathing import is_docker_runtime


_BOGOTA_TZ = "America/Bogota"
_logger = logging.getLogger(__name__)
# Si el scheduler se retrasa (servidor ocupado o reiniciado justo a las 10:00)
# el job se corre igual en vez de descartarse (el default de APScheduler es 1 s).
_DAILY_MISFIRE_GRACE_SECONDS = 3600
_scheduler = BackgroundScheduler(timezone=_BOGOTA_TZ)

_DAILY_JOBS = [
    "load_maestra_lonas",
    "load_maestra_arre",
    "load_tabla_descarta_curva",
    "load_tabla_metas",
    "load_tabla_nacional",
    "bajas_exportado",
]

# Se corren en este orden (no en paralelo con el resto de _DAILY_JOBS) porque
# desviacion_produccion consume el output de production_pipeline_curvas y el
# runner no garantiza el orden de ejecucion entre jobs distintos.
_SEQUENTIAL_DAILY_JOBS = ["production_pipeline_curvas", "desviacion_produccion"]
_SEQUENTIAL_JOB_POLL_SECONDS = 5


def _schedule_daily_job(job_id: str) -> None:
    def _runner() -> None:
        try:
            start_job(job_id, triggered_by="scheduler")
        except RuntimeError:
            # Ya hay una corrida en progreso; se omite esta ejecución
            pass
        except Exception:  # noqa: BLE001
            _logger.exception("No se pudo iniciar el job diario '%s'.", job_id)

    _scheduler.add_job(
        _runner,
        CronTrigger(hour=10, minute=0, timezone=_BOGOTA_TZ),
        id=f"{job_id}_daily",
        replace_existing=True,
        misfire_grace_time=_DAILY_MISFIRE_GRACE_SECONDS,
        coalesce=True,
    )


def _schedule_sequential_daily_jobs(job_ids: list[str]) -> None:
    def _runner() -> None:
        for job_id in job_ids:
            try:
                start_job(job_id, triggered_by="scheduler")
            except RuntimeError:
                # Ya hay una corrida en progreso para este job; se omite y se
                # sigue con el siguiente para no bloquear la cadena completa.
                continue
            except Exception:  # noqa: BLE001
                _logger.exception("No se pudo iniciar el job diario '%s'.", job_id)
                continue
            while count_running_jobs(job_id) > 0:
                time.sleep(_SEQUENTIAL_JOB_POLL_SECONDS)

    _scheduler.add_job(
        _runner,
        CronTrigger(hour=10, minute=0, timezone=_BOGOTA_TZ),
        id="_".join(job_ids) + "_daily",
        replace_existing=True,
        misfire_grace_time=_DAILY_MISFIRE_GRACE_SECONDS,
        coalesce=True,
    )


def _schedule_stale_runs_sweeper() -> None:
    _scheduler.add_job(
        fail_all_stale_runs,
        IntervalTrigger(minutes=1, timezone=_BOGOTA_TZ),
        id="etl_stale_runs_sweeper",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )

# Directorio del build de Vite
_FRONTEND_DIST = Path(__file__).parent.parent / "frontend" / "dist"


@asynccontextmanager
async def _lifespan(app: FastAPI):
    bootstrap_jobs()
    if settings.SCHEDULER_ENABLED:
        for _job_id in _DAILY_JOBS:
            _schedule_daily_job(_job_id)
        _schedule_sequential_daily_jobs(_SEQUENTIAL_DAILY_JOBS)
    else:
        _logger.warning("SCHEDULER_ENABLED=false: no se programan los jobs diarios de las 10:00.")
    if settings.DEV_OUTPUT_DIR.strip():
        _logger.warning("MODO DESARROLLO: las salidas de los jobs van a %s", settings.DEV_OUTPUT_DIR)
    _schedule_stale_runs_sweeper()
    _scheduler.start()
    yield
    _scheduler.shutdown(wait=False)


def create_app() -> FastAPI:
    app = FastAPI(
        title=settings.APP_NAME,
        version=settings.APP_VERSION,
        debug=settings.DEBUG,
        lifespan=_lifespan,
    )

    # CORS: permite el dev server de Vite en http://localhost:5173
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:5173",
            "http://127.0.0.1:5173",
        ],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.mount("/static", StaticFiles(directory=str(settings.STATIC_DIR)), name="static")

    # Servir assets del build de Vite si el directorio existe
    if (_FRONTEND_DIST / "assets").exists():
        app.mount("/assets", StaticFiles(directory=str(_FRONTEND_DIST / "assets")), name="frontend-assets")

    @app.get("/health", include_in_schema=False)
    async def health_check() -> dict[str, object]:
        shares_ok, shares = check_all_shares()
        faltantes = [str(item["share"]) for item in shares if not item["ok"]]
        # El runtime detectado manda sobre APP_ENV: is_docker_runtime() lee la
        # variable del proceso, asi que un .env con APP_ENV=docker usado para
        # correr en Windows no cambia como se resuelven las rutas.
        runtime = "docker" if is_docker_runtime() else "local"
        return {
            "status": "ok" if shares_ok else "degraded",
            "message": (
                "Todos los shares accesibles"
                if shares_ok
                else f"Sin acceso a: {', '.join(faltantes)}"
            ),
            "runtime": runtime,
            "app_env": settings.APP_ENV,
            "shares": shares,
        }

    app.include_router(api_router)
    app.include_router(config_router)
    app.include_router(data_science_router)
    app.include_router(compras_router)

    # SPA catch-all: sirve index.html del build de Vite para cualquier ruta
    # que no haya sido resuelta por los routers/mounts anteriores (Vue Router
    # maneja el enrutamiento del lado del cliente a partir de ahi).
    _index = _FRONTEND_DIST / "index.html"

    @app.get("/", include_in_schema=False)
    async def spa_root() -> FileResponse:
        return FileResponse(str(_index))

    @app.get("/{full_path:path}", include_in_schema=False)
    async def spa_catch_all(full_path: str) -> FileResponse:
        return FileResponse(str(_index))

    return app


app = create_app()

