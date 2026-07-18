from __future__ import annotations

from pathlib import Path
import subprocess

from cylinder_coil_dataset.sampling import generate_candidate_plan
from cylinder_coil_dataset import state as state_module
from cylinder_coil_dataset.state import (
    CandidateState,
    append_simulation_event,
    candidate_states,
    supervisor_log,
)
from cylinder_coil_dataset import supervisor as supervisor_module
from cylinder_coil_dataset.supervisor import ConsoleProgress, PlanScan, scan_plan, select_next_chunk


def test_supervisor_log_console_matches_breast_resume_format(
    monkeypatch,
    capsys,
    test_config: dict,
) -> None:
    monkeypatch.setattr(
        state_module.time,
        "strftime",
        lambda _format: "2026-07-15 16:00:00",
    )

    supervisor_log(test_config, "cycle=1 scan from row=1", console=True)

    assert capsys.readouterr().out == (
        "Supervisor: 2026-07-15 16:00:00 | cycle=1 scan from row=1\n"
    )
    log_path = Path(test_config["dataset"]["root_dir"]) / "logs" / "supervisor_log.txt"
    assert log_path.read_text(encoding="utf-8") == (
        "2026-07-15 16:00:00 | cycle=1 scan from row=1\n"
    )


def test_infrastructure_error_does_not_consume_candidate_quota(test_config: dict) -> None:
    row = {
        "candidate_id": "sample_000001",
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
        "candidate_id": "sample_000001",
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
        "candidate_id": "sample_000002",
        "A": 4,
        "sobol_index": 1,
        "candidate_role": "main",
    }
    append_simulation_event(test_config, row, "attempt_start", attempt_number=1)
    append_simulation_event(test_config, row, "solver_start", attempt_number=1)

    state = candidate_states(test_config)[row["candidate_id"]]

    assert state.attempts == 0
    assert state.last_status == "solver_start"


def test_supervisor_selects_global_ordered_main_chunk(test_config: dict) -> None:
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
        "sample_000001",
        "sample_000002",
        "sample_000003",
    ]


def test_resume_scan_logs_every_100_rows_and_the_final_position(
    monkeypatch,
    test_config: dict,
) -> None:
    plan, _ = generate_candidate_plan(test_config)
    completed_ids = {f"sample_{index:06d}" for index in range(1, 206)}
    scan = PlanScan(
        completed_ids=completed_ids,
        completed_by_a={4: 0, 8: 0, 12: 0, 16: 0},
        rejected_by_a={4: 0, 8: 0, 12: 0, 16: 0},
        pending_by_a={4: 0, 8: 0, 12: 0, 16: 0},
        conflicts=[],
    )
    messages: list[str] = []
    test_config["cst"]["supervisor_scan_log_every"] = 100
    monkeypatch.setattr(supervisor_module, "candidate_states", lambda _config: {})
    monkeypatch.setattr(
        supervisor_module,
        "supervisor_log",
        lambda _config, message, console=False: messages.append(message),
    )

    index = supervisor_module._find_resume_candidate_index(
        test_config,
        plan,
        scan,
        start_index=0,
        phase="scan",
    )

    assert index == 205
    assert messages == [
        "scan checked through row=101",
        "scan checked through row=201",
        "scan completed through row=206",
    ]


def test_resume_scan_with_seven_complete_samples_selects_sample_eight(
    monkeypatch,
    test_config: dict,
) -> None:
    plan, _ = generate_candidate_plan(test_config)
    completed_ids = {f"sample_{index:06d}" for index in range(1, 8)}
    scan = PlanScan(
        completed_ids=completed_ids,
        completed_by_a={4: 0, 8: 0, 12: 0, 16: 0},
        rejected_by_a={4: 0, 8: 0, 12: 0, 16: 0},
        pending_by_a={4: 0, 8: 0, 12: 0, 16: 0},
        conflicts=[],
    )
    messages: list[str] = []
    monkeypatch.setattr(supervisor_module, "candidate_states", lambda _config: {})
    monkeypatch.setattr(
        supervisor_module,
        "supervisor_log",
        lambda _config, message, console=False: messages.append(message),
    )

    index = supervisor_module._find_resume_candidate_index(
        test_config,
        plan,
        scan,
        start_index=0,
        phase="blocked scan",
    )

    assert index == 7
    assert str(plan.iloc[index]["candidate_id"]) == "sample_000008"
    assert messages == ["blocked scan completed through row=8"]


def test_startup_cleanup_is_limited_to_approved_user_cst_processes(
    monkeypatch,
    test_config: dict,
) -> None:
    killed: list[str] = []
    messages: list[str] = []

    def fake_taskkill(process_name: str) -> subprocess.CompletedProcess[str]:
        killed.append(process_name)
        return subprocess.CompletedProcess(
            args=["taskkill"],
            returncode=128,
            stdout="process not found",
            stderr="",
        )

    monkeypatch.setattr(supervisor_module, "_taskkill_image", fake_taskkill)
    monkeypatch.setattr(
        supervisor_module,
        "supervisor_log",
        lambda _config, message, console=False: messages.append(message),
    )

    supervisor_module._cleanup_cst_processes_on_start(test_config)

    assert killed == test_config["cst"]["supervisor_cleanup_process_names"]
    forbidden = {
        "cst_dc_main_controller_2026.exe",
        "cst_dc_solver_server_2026.exe",
        "lmgrd.exe",
        "cstd.exe",
    }
    assert forbidden.isdisjoint({name.lower() for name in killed})
    assert messages[0] == "cleanup CST processes after start"
    assert all("returncode=128" in message for message in messages[1:])


def test_startup_cleanup_stops_on_taskkill_permission_failure(
    monkeypatch,
    test_config: dict,
) -> None:
    monkeypatch.setattr(
        supervisor_module,
        "_taskkill_image",
        lambda _name: subprocess.CompletedProcess(
            args=["taskkill"],
            returncode=1,
            stdout="",
            stderr="Access is denied.",
        ),
    )
    monkeypatch.setattr(supervisor_module, "supervisor_log", lambda *_args, **_kwargs: None)

    try:
        supervisor_module._cleanup_cst_processes_on_start(test_config)
    except supervisor_module.SupervisorError as exc:
        assert "Access is denied" in str(exc)
    else:
        raise AssertionError("permission failure must stop the supervisor")


def test_supervisor_uses_global_reserve_after_main_is_terminal(
    monkeypatch,
    test_config: dict,
) -> None:
    plan, _ = generate_candidate_plan(test_config)
    completed_ids = {f"sample_{index:06d}" for index in range(1, 12000)}
    states = {
        "sample_012000": CandidateState(attempts=4, rejected=True),
    }
    monkeypatch.setattr(supervisor_module, "candidate_states", lambda _config: states)
    scan = PlanScan(
        completed_ids=completed_ids,
        completed_by_a={4: 3000, 8: 3000, 12: 2999, 16: 3000},
        rejected_by_a={4: 1, 8: 0, 12: 0, 16: 0},
        pending_by_a={4: 1095, 8: 1096, 12: 1096, 16: 1096},
        conflicts=[],
    )
    chunk = select_next_chunk(test_config, plan, scan, limit=10)
    assert [row["candidate_id"] for row in chunk] == ["sample_012001"]


def test_global_target_does_not_require_per_a_quotas(test_config: dict) -> None:
    plan, _ = generate_candidate_plan(test_config)
    completed_ids = {f"sample_{index:06d}" for index in range(1, 12001)}
    scan = PlanScan(
        completed_ids=completed_ids,
        completed_by_a={4: 3100, 8: 2900, 12: 3050, 16: 2950},
        rejected_by_a={4: 0, 8: 0, 12: 0, 16: 0},
        pending_by_a={4: 996, 8: 1196, 12: 1046, 16: 1146},
        conflicts=[],
    )

    assert select_next_chunk(test_config, plan, scan) == []


def test_progress_uses_valid_total_numeric_id_and_stage_text(
    monkeypatch,
    capsys,
    test_config: dict,
) -> None:
    scan = PlanScan(
        completed_ids={"sample_000001", "sample_000002"},
        completed_by_a={4: 1, 8: 1, 12: 0, 16: 0},
        rejected_by_a={4: 0, 8: 0, 12: 0, 16: 0},
        pending_by_a={4: 0, 8: 0, 12: 0, 16: 0},
        conflicts=[],
    )
    monkeypatch.setattr(supervisor_module.time, "monotonic", lambda: 100.0)
    progress = ConsoleProgress(test_config, width=10)
    monkeypatch.setattr(supervisor_module.time, "monotonic", lambda: 105.0)

    progress.update(scan, "sample_000003 | solve CST")

    output = capsys.readouterr().out
    assert "[    2/12000" in output
    assert "sample_000003 | solve CST" in output
    assert "5.0s" in output


def test_scan_rejects_unplanned_legacy_raw_staging_and_log_entries(
    test_config: dict,
) -> None:
    plan, metadata = generate_candidate_plan(test_config)
    root = Path(test_config["dataset"]["root_dir"])
    (root / "raw" / "A04_sobol_0000").mkdir(parents=True)
    (root / ".staging" / "A04_sobol_0001_attempt1_deadbeef").mkdir(parents=True)
    append_simulation_event(
        test_config,
        {
            "candidate_id": "A04_sobol_0002",
            "A": 4,
            "sobol_index": 2,
            "candidate_role": "main",
        },
        "attempt_start",
        attempt_number=1,
    )

    scan = scan_plan(
        test_config,
        plan,
        str(metadata["model_sha256"]),
        str(metadata["experiment_sha256"]),
    )

    reasons = {item["reason"] for item in scan.conflicts}
    assert any("raw entry" in reason for reason in reasons)
    assert any("staging entry" in reason for reason in reasons)
    assert any("simulation-log entry" in reason for reason in reasons)


def test_reopened_state_resets_attempts(test_config: dict) -> None:
    row = {
        "candidate_id": "sample_000002",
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
        ["sample_000001"],
    )

    assert return_code == 0
    assert captured["creationflags"] == 0


def test_progress_counts_atomically_published_sample_when_ok_event_is_skipped(
    monkeypatch,
    test_config: dict,
) -> None:
    raw_root = Path(test_config["dataset"]["root_dir"]) / "raw"
    (raw_root / "sample_000001").mkdir(parents=True)
    observed_completed: list[set[str]] = []

    class FakeProcess:
        pid = 12345

        def __init__(self) -> None:
            self.poll_count = 0

        def poll(self) -> int | None:
            self.poll_count += 1
            return None if self.poll_count == 1 else 0

    class FakeJob:
        @staticmethod
        def assign(_process) -> None:
            return None

        @staticmethod
        def close() -> None:
            return None

    class RecordingProgress:
        @staticmethod
        def update(_scan, _status, live_completed_ids=None) -> None:
            observed_completed.append(set(live_completed_ids or set()))

        @staticmethod
        def newline() -> None:
            return None

    events = iter(
        [
            {
                "timestamp": "1",
                "candidate_id": "sample_000001",
                "attempt_number": "1",
                "status": "solver_start",
            },
            {
                "timestamp": "2",
                "candidate_id": "sample_000002",
                "attempt_number": "1",
                "status": "open_project",
            },
        ]
    )
    latest = {"timestamp": "2", "candidate_id": "sample_000002", "status": "open_project"}

    def fake_latest(*_args):
        return next(events, latest)

    monkeypatch.setattr(supervisor_module, "WindowsKillOnCloseJob", FakeJob)
    monkeypatch.setattr(supervisor_module.subprocess, "Popen", lambda *_args, **_kwargs: FakeProcess())
    monkeypatch.setattr(supervisor_module, "_latest_chunk_event", fake_latest)
    monkeypatch.setattr(supervisor_module, "_windows_descendant_processes", lambda _pid: [])
    monkeypatch.setattr(supervisor_module.time, "sleep", lambda _seconds: None)
    scan = PlanScan(
        completed_ids=set(),
        completed_by_a={4: 0, 8: 0, 12: 0, 16: 0},
        rejected_by_a={4: 0, 8: 0, 12: 0, 16: 0},
        pending_by_a={4: 4096, 8: 4096, 12: 4096, 16: 4096},
        conflicts=[],
    )

    code = supervisor_module._run_child_process(
        test_config,
        ["sample_000001", "sample_000002"],
        progress=RecordingProgress(),
        scan=scan,
    )

    assert code == 0
    assert observed_completed
    assert all(value == {"sample_000001"} for value in observed_completed)


def test_first_sample_gate_stops_before_burning_more_candidates(
    monkeypatch,
    test_config: dict,
) -> None:
    selected_limits: list[int | None] = []
    child_calls: list[list[str]] = []
    row = {
        "candidate_id": "sample_000001",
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
    monkeypatch.setattr(supervisor_module, "_cleanup_cst_processes_on_start", lambda _config: None)
    monkeypatch.setattr(supervisor_module, "DatasetRunLock", FakeLock)
    monkeypatch.setattr(supervisor_module, "ConsoleProgress", FakeProgress)
    monkeypatch.setattr(supervisor_module, "count_solver_start_events", lambda _config: 0)
    monkeypatch.setattr(supervisor_module, "supervisor_log", lambda *_args, **_kwargs: None)

    code = supervisor_module.run_supervisor(test_config)

    assert code == supervisor_module.EXIT_FIRST_SAMPLE_FAILED
    assert selected_limits == [1]
    assert child_calls == [["sample_000001"]]


def test_supervisor_restart_scans_from_row_one_then_launches_sample_eight(
    monkeypatch,
    test_config: dict,
) -> None:
    plan, _ = generate_candidate_plan(test_config)
    completed_ids = {f"sample_{index:06d}" for index in range(1, 8)}
    scan = PlanScan(
        completed_ids=completed_ids,
        completed_by_a={4: 0, 8: 0, 12: 0, 16: 0},
        rejected_by_a={4: 0, 8: 0, 12: 0, 16: 0},
        pending_by_a={4: 0, 8: 0, 12: 0, 16: 0},
        conflicts=[],
    )
    messages: list[str] = []
    cleanup_calls: list[str] = []
    child_calls: list[list[str]] = []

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

    schema_path = Path(test_config["dataset"]["root_dir"]) / "plans" / "result_tree_schema.json"
    schema_path.parent.mkdir(parents=True, exist_ok=True)
    schema_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        supervisor_module,
        "validate_plan_files",
        lambda _config: (plan, {"model_sha256": "m", "experiment_sha256": "e"}),
    )
    monkeypatch.setattr(supervisor_module, "model_sha256", lambda _config: "m")
    monkeypatch.setattr(
        supervisor_module,
        "experiment_sha256",
        lambda _config, model_hash=None: "e",
    )
    monkeypatch.setattr(supervisor_module, "runtime_config_sha256", lambda _config: "r")
    monkeypatch.setattr(supervisor_module, "scan_plan", lambda *_args, **_kwargs: scan)
    monkeypatch.setattr(
        supervisor_module,
        "mark_exhausted_candidates_rejected",
        lambda *_args, **_kwargs: [],
    )
    monkeypatch.setattr(supervisor_module, "candidate_states", lambda _config: {})
    monkeypatch.setattr(supervisor_module, "DatasetRunLock", FakeLock)
    monkeypatch.setattr(supervisor_module, "ConsoleProgress", FakeProgress)
    monkeypatch.setattr(supervisor_module, "count_solver_start_events", lambda _config: 0)
    monkeypatch.setattr(
        supervisor_module,
        "_cleanup_cst_processes_on_start",
        lambda _config: cleanup_calls.append("cleanup"),
    )
    monkeypatch.setattr(
        supervisor_module,
        "_run_child_process",
        lambda _config, ids, **_kwargs: child_calls.append(ids) or 0,
    )
    monkeypatch.setattr(
        supervisor_module,
        "supervisor_log",
        lambda _config, message, console=False: messages.append(message),
    )

    code = supervisor_module.run_supervisor(test_config, limit=1)

    assert code == supervisor_module.EXIT_OK
    assert cleanup_calls == ["cleanup"]
    assert child_calls == [["sample_000008"]]
    assert "cycle=1 scan from row=1" in messages
    assert "blocked scan completed through row=8" in messages
    assert "scan completed through row=8" in messages
    assert "cycle=1, launch sample_000008, start=7, limit=1" in messages


def test_dry_run_does_not_cleanup_cst_or_acquire_run_lock(
    monkeypatch,
    test_config: dict,
) -> None:
    plan, _ = generate_candidate_plan(test_config)
    scan = PlanScan(
        completed_ids=set(),
        completed_by_a={4: 0, 8: 0, 12: 0, 16: 0},
        rejected_by_a={4: 0, 8: 0, 12: 0, 16: 0},
        pending_by_a={4: 4096, 8: 4096, 12: 4096, 16: 4096},
        conflicts=[],
    )
    monkeypatch.setattr(
        supervisor_module,
        "validate_plan_files",
        lambda _config: (plan, {"model_sha256": "m", "experiment_sha256": "e"}),
    )
    monkeypatch.setattr(supervisor_module, "model_sha256", lambda _config: "m")
    monkeypatch.setattr(
        supervisor_module,
        "experiment_sha256",
        lambda _config, model_hash=None: "e",
    )
    monkeypatch.setattr(supervisor_module, "scan_plan", lambda *_args: scan)
    monkeypatch.setattr(
        supervisor_module,
        "_cleanup_cst_processes_on_start",
        lambda _config: (_ for _ in ()).throw(AssertionError("dry-run must not clean CST")),
    )
    monkeypatch.setattr(
        supervisor_module,
        "DatasetRunLock",
        lambda *_args: (_ for _ in ()).throw(AssertionError("dry-run must not lock")),
    )

    assert supervisor_module.run_supervisor(test_config, limit=1, dry_run=True) == 0


def test_supervisor_resource_exhaustion_waits_then_rescans_and_resumes(
    monkeypatch,
    test_config: dict,
) -> None:
    plan, _ = generate_candidate_plan(test_config)
    scan = PlanScan(
        completed_ids=set(),
        completed_by_a={4: 0, 8: 0, 12: 0, 16: 0},
        rejected_by_a={4: 0, 8: 0, 12: 0, 16: 0},
        pending_by_a={4: 4096, 8: 4096, 12: 4096, 16: 4096},
        conflicts=[],
    )
    messages: list[str] = []
    sleeps: list[float] = []
    child_return_codes = iter([supervisor_module.EXIT_RESOURCE_EXHAUSTED, 0])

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

    schema_path = Path(test_config["dataset"]["root_dir"]) / "plans" / "result_tree_schema.json"
    schema_path.parent.mkdir(parents=True, exist_ok=True)
    schema_path.write_text("{}", encoding="utf-8")
    test_config["cst"]["resource_retry_pause_seconds"] = 60
    test_config["cst"]["resource_failure_limit"] = 10

    monkeypatch.setattr(
        supervisor_module,
        "validate_plan_files",
        lambda _config: (plan, {"model_sha256": "m", "experiment_sha256": "e"}),
    )
    monkeypatch.setattr(supervisor_module, "model_sha256", lambda _config: "m")
    monkeypatch.setattr(
        supervisor_module,
        "experiment_sha256",
        lambda _config, model_hash=None: "e",
    )
    monkeypatch.setattr(supervisor_module, "runtime_config_sha256", lambda _config: "r")
    monkeypatch.setattr(supervisor_module, "scan_plan", lambda *_args, **_kwargs: scan)
    monkeypatch.setattr(
        supervisor_module,
        "mark_exhausted_candidates_rejected",
        lambda *_args, **_kwargs: [],
    )
    monkeypatch.setattr(supervisor_module, "candidate_states", lambda _config: {})
    monkeypatch.setattr(supervisor_module, "DatasetRunLock", FakeLock)
    monkeypatch.setattr(supervisor_module, "ConsoleProgress", FakeProgress)
    monkeypatch.setattr(supervisor_module, "count_solver_start_events", lambda _config: 0)
    monkeypatch.setattr(
        supervisor_module,
        "_cleanup_cst_processes_on_start",
        lambda _config: None,
    )
    monkeypatch.setattr(
        supervisor_module,
        "_run_child_process",
        lambda *_args, **_kwargs: next(child_return_codes),
    )
    monkeypatch.setattr(
        supervisor_module,
        "supervisor_log",
        lambda _config, message, console=False: messages.append(message),
    )
    monkeypatch.setattr(supervisor_module.time, "sleep", sleeps.append)

    code = supervisor_module.run_supervisor(test_config, limit=1)

    assert code == supervisor_module.EXIT_OK
    assert sleeps == [60]
    assert messages.count("cycle=1 scan from row=1") == 1
    assert messages.count("cycle=2 scan from row=1") == 1
    assert "resource exhausted (1/10); auto-resume in 60s" in messages


def test_supervisor_stops_after_ten_consecutive_resource_failures(
    monkeypatch,
    test_config: dict,
) -> None:
    plan, _ = generate_candidate_plan(test_config)
    scan = PlanScan(
        completed_ids=set(),
        completed_by_a={4: 0, 8: 0, 12: 0, 16: 0},
        rejected_by_a={4: 0, 8: 0, 12: 0, 16: 0},
        pending_by_a={4: 4096, 8: 4096, 12: 4096, 16: 4096},
        conflicts=[],
    )
    messages: list[str] = []
    sleeps: list[float] = []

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

    schema_path = Path(test_config["dataset"]["root_dir"]) / "plans" / "result_tree_schema.json"
    schema_path.parent.mkdir(parents=True, exist_ok=True)
    schema_path.write_text("{}", encoding="utf-8")
    test_config["cst"]["resource_retry_pause_seconds"] = 60
    test_config["cst"]["resource_failure_limit"] = 10

    monkeypatch.setattr(
        supervisor_module,
        "validate_plan_files",
        lambda _config: (plan, {"model_sha256": "m", "experiment_sha256": "e"}),
    )
    monkeypatch.setattr(supervisor_module, "model_sha256", lambda _config: "m")
    monkeypatch.setattr(
        supervisor_module,
        "experiment_sha256",
        lambda _config, model_hash=None: "e",
    )
    monkeypatch.setattr(supervisor_module, "runtime_config_sha256", lambda _config: "r")
    monkeypatch.setattr(supervisor_module, "scan_plan", lambda *_args, **_kwargs: scan)
    monkeypatch.setattr(
        supervisor_module,
        "mark_exhausted_candidates_rejected",
        lambda *_args, **_kwargs: [],
    )
    monkeypatch.setattr(supervisor_module, "candidate_states", lambda _config: {})
    monkeypatch.setattr(supervisor_module, "DatasetRunLock", FakeLock)
    monkeypatch.setattr(supervisor_module, "ConsoleProgress", FakeProgress)
    monkeypatch.setattr(supervisor_module, "count_solver_start_events", lambda _config: 0)
    monkeypatch.setattr(
        supervisor_module,
        "_cleanup_cst_processes_on_start",
        lambda _config: None,
    )
    monkeypatch.setattr(
        supervisor_module,
        "_run_child_process",
        lambda *_args, **_kwargs: supervisor_module.EXIT_RESOURCE_EXHAUSTED,
    )
    monkeypatch.setattr(
        supervisor_module,
        "supervisor_log",
        lambda _config, message, console=False: messages.append(message),
    )
    monkeypatch.setattr(supervisor_module.time, "sleep", sleeps.append)

    code = supervisor_module.run_supervisor(test_config, limit=1)

    assert code == supervisor_module.EXIT_RESOURCE_EXHAUSTED
    assert sleeps == [60] * 9
    assert "resource exhausted (9/10); auto-resume in 60s" in messages
    assert "STOP resource exhausted after 10 consecutive failures" in messages


def test_successful_child_resets_consecutive_resource_failure_count(
    monkeypatch,
    test_config: dict,
) -> None:
    plan, _ = generate_candidate_plan(test_config)
    scan = PlanScan(
        completed_ids=set(),
        completed_by_a={4: 0, 8: 0, 12: 0, 16: 0},
        rejected_by_a={4: 0, 8: 0, 12: 0, 16: 0},
        pending_by_a={4: 4096, 8: 4096, 12: 4096, 16: 4096},
        conflicts=[],
    )
    messages: list[str] = []
    sleeps: list[float] = []
    child_calls: list[list[str]] = []
    child_return_codes = iter(
        [
            supervisor_module.EXIT_RESOURCE_EXHAUSTED,
            supervisor_module.EXIT_OK,
            supervisor_module.EXIT_RESOURCE_EXHAUSTED,
            supervisor_module.EXIT_RESOURCE_EXHAUSTED,
        ]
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

    schema_path = Path(test_config["dataset"]["root_dir"]) / "plans" / "result_tree_schema.json"
    schema_path.parent.mkdir(parents=True, exist_ok=True)
    schema_path.write_text("{}", encoding="utf-8")
    test_config["cst"]["resource_retry_pause_seconds"] = 60
    test_config["cst"]["resource_failure_limit"] = 2

    monkeypatch.setattr(
        supervisor_module,
        "validate_plan_files",
        lambda _config: (plan, {"model_sha256": "m", "experiment_sha256": "e"}),
    )
    monkeypatch.setattr(supervisor_module, "model_sha256", lambda _config: "m")
    monkeypatch.setattr(
        supervisor_module,
        "experiment_sha256",
        lambda _config, model_hash=None: "e",
    )
    monkeypatch.setattr(supervisor_module, "runtime_config_sha256", lambda _config: "r")
    monkeypatch.setattr(supervisor_module, "scan_plan", lambda *_args, **_kwargs: scan)
    monkeypatch.setattr(
        supervisor_module,
        "mark_exhausted_candidates_rejected",
        lambda *_args, **_kwargs: [],
    )
    monkeypatch.setattr(supervisor_module, "candidate_states", lambda _config: {})
    monkeypatch.setattr(supervisor_module, "DatasetRunLock", FakeLock)
    monkeypatch.setattr(supervisor_module, "ConsoleProgress", FakeProgress)
    monkeypatch.setattr(supervisor_module, "count_solver_start_events", lambda _config: 0)
    monkeypatch.setattr(
        supervisor_module,
        "_cleanup_cst_processes_on_start",
        lambda _config: None,
    )

    def run_child(_config, ids, **_kwargs):
        child_calls.append(ids)
        return next(child_return_codes)

    monkeypatch.setattr(supervisor_module, "_run_child_process", run_child)
    monkeypatch.setattr(
        supervisor_module,
        "supervisor_log",
        lambda _config, message, console=False: messages.append(message),
    )
    monkeypatch.setattr(supervisor_module.time, "sleep", sleeps.append)

    code = supervisor_module.run_supervisor(test_config)

    assert code == supervisor_module.EXIT_RESOURCE_EXHAUSTED
    assert len(child_calls) == 4
    assert sleeps == [60, 60]
    assert messages.count("resource exhausted (1/2); auto-resume in 60s") == 2
    assert "STOP resource exhausted after 2 consecutive failures" in messages
