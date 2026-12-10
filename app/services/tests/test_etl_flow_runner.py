import unittest
from unittest.mock import patch

from app.services.etl import runner


class _ImmediateThread:
    """Reemplaza threading.Thread para correr el coordinador en linea."""

    def __init__(self, target, args=(), **_kwargs):
        self._target = target
        self._args = args

    def start(self):
        self._target(*self._args)


class StartFlowTests(unittest.TestCase):
    def _patch_common(self, statuses: dict[int, str]):
        started: list[tuple[str, dict | None]] = []

        def fake_start_job(job_id, triggered_by="web", params=None):
            started.append((job_id, params))
            return len(started)  # run_id 1, 2, ...

        patches = [
            patch.object(runner, "get_job", return_value=object()),
            patch.object(runner, "start_job", side_effect=fake_start_job),
            patch.object(runner.etl_repository, "upsert_last_job_params"),
            patch.object(runner.etl_repository, "get_run_status", side_effect=lambda run_id: statuses.get(run_id)),
            patch.object(runner.threading, "Thread", _ImmediateThread),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return started

    def test_runs_next_step_only_after_previous_succeeds(self) -> None:
        started = self._patch_common({1: "success", 2: "success"})

        run_id = runner.start_flow([("a", {"x": 1}), ("b", {"tipo": "AJUSTE"})])

        self.assertEqual(run_id, 1)
        self.assertEqual(started, [("a", {"x": 1}), ("b", {"tipo": "AJUSTE"})])

    def test_stops_when_a_step_fails(self) -> None:
        started = self._patch_common({1: "failed"})

        runner.start_flow([("a", None), ("b", None)])

        self.assertEqual([job_id for job_id, _ in started], ["a"])

    def test_stops_when_a_step_is_cancelled(self) -> None:
        started = self._patch_common({1: "cancelado"})

        runner.start_flow([("a", None), ("b", None)])

        self.assertEqual([job_id for job_id, _ in started], ["a"])

    def test_rejects_unknown_job_before_starting_anything(self) -> None:
        started = self._patch_common({})
        with patch.object(runner, "get_job", side_effect=lambda job_id: None if job_id == "b" else object()):
            with self.assertRaises(ValueError):
                runner.start_flow([("a", None), ("b", None)])
        self.assertEqual(started, [])


if __name__ == "__main__":
    unittest.main()
