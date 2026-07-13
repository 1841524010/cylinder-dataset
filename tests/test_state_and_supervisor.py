from __future__ import annotations

from cylinder_coil_dataset.sampling import generate_candidate_plan
from cylinder_coil_dataset.state import CandidateState, append_simulation_event, candidate_states
from cylinder_coil_dataset import supervisor as supervisor_module
from cylinder_coil_dataset.supervisor import PlanScan, select_next_chunk


def test_infrastructure_error_does_not_consume_candidate_quota(test_config: dict) -> None:
    row = {
        "candidate_id": "A04_sobol_0000",
        "A": 4,
        "sobol_index": 0,
        "candidate_role": "main",
    }
    append_simulation_event(test_config, row, "attempt_start", attempt_number=1)
    append_simulation_event(test_config, row, "infrastructure_error", attempt_number=1)
    state = candidate_states(test_config)[row["candidate_id"]]
    assert state.attempts == 0
    assert state.infrastructure_errors == 1


def test_user_interruption_does_not_consume_candidate_quota(test_config: dict) -> None:
    row = {
        "candidate_id": "A04_sobol_0000",
        "A": 4,
        "sobol_index": 0,
        "candidate_role": "main",
    }
    append_simulation_event(test_config, row, "attempt_start", attempt_number=1)
    append_simulation_event(test_config, row, "solver_start", attempt_number=1)
    append_simulation_event(test_config, row, "interrupted", attempt_number=1)

    state = candidate_states(test_config)[row["candidate_id"]]

    assert state.attempts == 0
    assert state.last_status == "interrupted"


def test_abruptly_stopped_active_attempt_does_not_consume_quota(test_config: dict) -> None:
    row = {
        "candidate_id": "A04_sobol_0001",
        "A": 4,
        "sobol_index": 1,
        "candidate_role": "main",
    }
    append_simulation_event(test_config, row, "attempt_start", attempt_number=1)
    append_simulation_event(test_config, row, "solver_start", attempt_number=1)

    state = candidate_states(test_config)[row["candidate_id"]]

    assert state.attempts == 0
    assert state.last_status == "solver_start"


def test_supervisor_selects_ordered_same_a_main_chunk(test_config: dict) -> None:
    plan, _ = generate_candidate_plan(test_config)
    scan = PlanScan(
        completed_ids=set(),
        completed_by_a={4: 0, 8: 0, 12: 0, 16: 0},
        rejected_by_a={4: 0, 8: 0, 12: 0, 16: 0},
        pending_by_a={4: 4096, 8: 4096, 12: 4096, 16: 4096},
        conflicts=[],
    )
    chunk = select_next_chunk(test_config, plan, scan, limit=3)
    assert [row["candidate_id"] for row in chunk] == [
        "A04_sobol_0000",
        "A04_sobol_0001",
        "A04_sobol_0002",
    ]
    assert {int(row["A"]) for row in chunk} == {4}


def test_supervisor_uses_only_same_a_reserve(monkeypatch, test_config: dict) -> None:
    plan, _ = generate_candidate_plan(test_config)
    completed_ids = {f"A04_sobol_{index:04d}" for index in range(2999)}
    states = {
        "A04_sobol_2999": CandidateState(attempts=4, rejected=True),
    }
    monkeypatch.setattr(supervisor_module, "candidate_states", lambda _config: states)
    scan = PlanScan(
        completed_ids=completed_ids,
        completed_by_a={4: 2999, 8: 0, 12: 0, 16: 0},
        rejected_by_a={4: 1, 8: 0, 12: 0, 16: 0},
        pending_by_a={4: 1096, 8: 4096, 12: 4096, 16: 4096},
        conflicts=[],
    )
    chunk = select_next_chunk(test_config, plan, scan, limit=10)
    assert [row["candidate_id"] for row in chunk] == ["A04_sobol_3000"]
    assert int(chunk[0]["A"]) == 4


def test_reopened_state_resets_attempts(test_config: dict) -> None:
    row = {
        "candidate_id": "A04_sobol_0001",
        "A": 4,
        "sobol_index": 1,
        "candidate_role": "main",
    }
    for number in range(1, 5):
        append_simulation_event(test_config, row, "attempt_start", attempt_number=number)
    append_simulation_event(test_config, row, "rejected", attempt_number=4)
    assert candidate_states(test_config)[row["candidate_id"]].rejected
    append_simulation_event(test_config, row, "reopened", reason="manual review")
    state = candidate_states(test_config)[row["candidate_id"]]
    assert state.attempts == 0
    assert not state.rejected


def test_supervised_child_stays_in_parent_console_group(
    monkeypatch,
    test_config: dict,
) -> None:
    """Ctrl+C must reach the child just as it does in oral/breast runners."""

    captured: dict[str, int] = {}

    class FakeProcess:
        pid = 12345

        @staticmethod
        def poll() -> int:
            return 0

    class FakeJob:
        @staticmethod
        def assign(_process) -> None:
            return None

        @staticmethod
        def close() -> None:
            return None

    def fake_popen(_command, **kwargs):
        captured["creationflags"] = int(kwargs.get("creationflags", 0))
        return FakeProcess()

    monkeypatch.setattr(supervisor_module, "WindowsKillOnCloseJob", FakeJob)
    monkeypatch.setattr(supervisor_module.subprocess, "Popen", fake_popen)

    return_code = supervisor_module._run_child_process(
        test_config,
        ["A04_sobol_0000"],
    )

    assert return_code == 0
    assert captured["creationflags"] == 0


def test_first_sample_gate_stops_before_burning_more_candidates(
    monkeypatch,
    test_config: dict,
) -> None:
    selected_limits: list[int | None] = []
    child_calls: list[list[str]] = []
    row = {
        "candidate_id": "A04_sobol_0000",
        "A": 4,
        "sobol_index": 0,
        "candidate_role": "main",
    }
    scan = PlanScan(
        completed_ids=set(),
        completed_by_a={4: 0, 8: 0, 12: 0, 16: 0},
        rejected_by_a={4: 0, 8: 0, 12: 0, 16: 0},
        pending_by_a={4: 4096, 8: 4096, 12: 4096, 16: 4096},
        conflicts=[],
    )

    class FakeLock:
        def __init__(self, *_args) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

    class FakeProgress:
        def __init__(self, _config) -> None:
            pass

        def update(self, *_args, **_kwargs) -> None:
            return None

        def newline(self) -> None:
            return None

    monkeypatch.setattr(
        supervisor_module,
        "validate_plan_files",
        lambda _config: ([row], {"model_sha256": "m", "experiment_sha256": "e"}),
    )
    monkeypatch.setattr(supervisor_module, "model_sha256", lambda _config: "m")
    monkeypatch.setattr(
        supervisor_module,
        "experiment_sha256",
        lambda _config, model_hash=None: "e",
    )
    monkeypatch.setattr(supervisor_module, "runtime_config_sha256", lambda _config: "r")
    monkeypatch.setattr(supervisor_module, "scan_plan", lambda *_args: scan)
    monkeypatch.setattr(supervisor_module, "mark_exhausted_candidates_rejected", lambda *_args, **_kwargs: [])

    def select(_config, _plan, _scan, limit=None):
        selected_limits.append(limit)
        return [row]

    def run_child(_config, candidate_ids, **_kwargs):
        child_calls.append(candidate_ids)
        return 0

    monkeypatch.setattr(supervisor_module, "select_next_chunk", select)
    monkeypatch.setattr(supervisor_module, "_run_child_process", run_child)
    monkeypatch.setattr(supervisor_module, "DatasetRunLock", FakeLock)
    monkeypatch.setattr(supervisor_module, "ConsoleProgress", FakeProgress)
    monkeypatch.setattr(supervisor_module, "count_solver_start_events", lambda _config: 0)
    monkeypatch.setattr(supervisor_module, "supervisor_log", lambda *_args, **_kwargs: None)

    code = supervisor_module.run_supervisor(test_config)

    assert code == supervisor_module.EXIT_FIRST_SAMPLE_FAILED
    assert selected_limits == [1]
    assert child_calls == [["A04_sobol_0000"]]
