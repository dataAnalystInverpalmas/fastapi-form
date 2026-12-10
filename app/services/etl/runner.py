from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
import inspect
import logging
import threading
from typing import Any

from app.core.settings import settings
from app.services.etl import repository as etl_repository
from app.services.etl.registry import get_job, list_jobs

logger = logging.getLogger(__name__)

_executor: ThreadPoolExecutor | None = None
_ACTIVE_FUTURES: dict[int, Any] = {}


def _executor_instance() -> ThreadPoolExecutor:
    global _executor
    if _executor is None:
        _executor = ThreadPoolExecutor(max_workers=settings.ETL_MAX_WORKERS)
    return _executor


def bootstrap_jobs() -> None:
    etl_repository.ensure_etl_tables()
    jobs = list_jobs()
    for job in jobs:
        etl_repository.upsert_job_definition(job)
    for job in jobs:
        etl_repository.fail_stale_runs(job_id=job.job_id, timeout_seconds=job.timeout_seconds)


def _invoke_runner(job_runner, params: dict[str, Any] | None) -> str:
    signature = inspect.signature(job_runner)
    accepts_params = len(signature.parameters) > 0
    if accepts_params:
        return job_runner(params or {})
    return job_runner()


def _run_job(run_id: int, job_id: str, params: dict[str, Any] | None = None) -> None:
    job = get_job(job_id)
    if job is None:
        etl_repository.update_run_failed(run_id, f"Job desconocido: {job_id}")
        return

    etl_repository.update_run_started(run_id)
    runner_executor = ThreadPoolExecutor(max_workers=1)
    runner_future = runner_executor.submit(_invoke_runner, job.runner, params)

    try:
        timeout_seconds = max(int(job.timeout_seconds or 0), 1)
        output_path = runner_future.result(timeout=timeout_seconds)
        etl_repository.update_run_success(run_id, output_path=output_path)
    except FuturesTimeoutError:
        runner_future.cancel()
        etl_repository.update_run_failed(
            run_id,
            f"Job '{job_id}' excedio el timeout de {job.timeout_seconds} segundos.",
        )
    except Exception as exc:  # noqa: BLE001
        etl_repository.update_run_failed(run_id, str(exc))
    finally:
        runner_executor.shutdown(wait=False, cancel_futures=True)
        _ACTIVE_FUTURES.pop(run_id, None)


def start_job(
    job_id: str,
    triggered_by: str = "web",
    params: dict[str, Any] | None = None,
) -> int:
    job = get_job(job_id)
    if job is None:
        raise ValueError(f"No existe el job '{job_id}'.")

    etl_repository.fail_stale_runs(job_id=job_id, timeout_seconds=job.timeout_seconds)

    if not job.allows_parallel and etl_repository.count_running_jobs(job_id) > 0:
        raise RuntimeError(f"El job '{job_id}' ya tiene una corrida en progreso.")

    run_id = etl_repository.create_run_with_params(
        job_id=job_id,
        triggered_by=triggered_by,
        params=params,
    )
    etl_repository.upsert_last_job_params(job_id=job_id, params=params)
    future = _executor_instance().submit(_run_job, run_id, job_id, params)
    _ACTIVE_FUTURES[run_id] = future
    return run_id


def _wait_run(run_id: int) -> str | None:
    """Espera a que termine la corrida run_id y devuelve su estado final."""
    future = _ACTIVE_FUTURES.get(run_id)
    if future is not None:
        try:
            future.result()
        except Exception:  # noqa: BLE001 - _run_job ya registra el error en la corrida
            pass
    return etl_repository.get_run_status(run_id)


def _continue_flow(first_run_id: int, rest: list[tuple[str, dict[str, Any] | None]], triggered_by: str) -> None:
    run_id = first_run_id
    for job_id, params in rest:
        status = _wait_run(run_id)
        if status != etl_repository.STATUS_SUCCESS:
            logger.warning(
                "Flujo detenido: la corrida %s termino en '%s'; no se ejecuta '%s'.", run_id, status, job_id
            )
            return
        try:
            run_id = start_job(job_id=job_id, triggered_by=triggered_by, params=params)
        except Exception:  # noqa: BLE001
            logger.exception("Flujo detenido: no se pudo iniciar '%s'.", job_id)
            return


def start_flow(
    steps: list[tuple[str, dict[str, Any] | None]],
    triggered_by: str = "flow",
) -> int:
    """Ejecuta los jobs de `steps` en orden, uno tras otro.

    El primero se encola de inmediato (sus errores, p. ej. 409 por corrida en
    curso, le llegan al llamador); los demas los lanza un hilo coordinador
    cuando el anterior termina en 'success'. Si un paso falla o se cancela, el
    flujo se detiene. El coordinador es un hilo aparte (no un worker del
    executor) para no ocupar un cupo de ETL_MAX_WORKERS mientras espera.
    Devuelve el run_id del primer paso.
    """
    if not steps:
        raise ValueError("El flujo no tiene pasos.")
    for job_id, _ in steps:
        if get_job(job_id) is None:
            raise ValueError(f"No existe el job '{job_id}'.")

    first_job_id, first_params = steps[0]
    first_run_id = start_job(job_id=first_job_id, triggered_by=triggered_by, params=first_params)
    rest = list(steps[1:])
    if rest:
        # Los pasos siguientes guardan sus params ya, para que el modal los
        # muestre como "ultimos usados" aunque aun no hayan arrancado.
        for job_id, params in rest:
            etl_repository.upsert_last_job_params(job_id=job_id, params=params)
        threading.Thread(
            target=_continue_flow,
            args=(first_run_id, rest, triggered_by),
            name=f"etl-flow-{first_run_id}",
            daemon=True,
        ).start()
    return first_run_id


def cancel_job(run_id: int) -> tuple[bool, str]:
    """Cancela una corrida en cola o solicita la cancelacion de una en curso.

    Una corrida 'queued' que aun no ha iniciado se cancela por completo.
    Una corrida 'running' no se puede interrumpir a mitad de ejecucion (el
    hilo de Python sigue corriendo), pero se marca como cancelada de
    inmediato para que la UI y el historial dejen de tratarla como activa;
    el resultado del hilo en segundo plano se ignora cuando termine.
    """
    future = _ACTIVE_FUTURES.get(run_id)
    if future is not None and future.cancel():
        _ACTIVE_FUTURES.pop(run_id, None)
        etl_repository.update_run_cancelled(run_id, "Cancelado por el usuario antes de iniciar.")
        return True, "La ejecucion en cola fue cancelada."

    updated = etl_repository.update_run_cancelled(
        run_id,
        "Cancelado por el usuario. Si el proceso ya habia iniciado, puede seguir "
        "corriendo en segundo plano, pero su resultado sera ignorado.",
    )
    if not updated:
        return False, "La ejecucion ya finalizo y no se puede cancelar."
    return True, "Se marco la ejecucion como cancelada."
