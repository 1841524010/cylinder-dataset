from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from .config import (
    dataset_paths,
    experiment_sha256,
    model_sha256,
    runtime_config_sha256,
)
from .quality import fast_sample_complete, load_result_tree_schema
from .sampling import validate_plan_files
from .windows_job import WindowsKillOnCloseJob, WindowsJobError
from .state import (
    DatasetRunLock,
    append_simulation_event,
    candidate_states,
    count_attempt_events,
    count_solver_start_events,
    read_simulation_events,
    supervisor_log,
)


EXIT_OK = 0
EXIT_RESERVE_EXHAUSTED = 3
EXIT_DATA_CONFLICT = 4
EXIT_FIRST_SAMPLE_FAILED = 5
EXIT_INFRASTRUCTURE = 75
EXIT_RESOURCE_EXHAUSTED = 76


class SupervisorError(RuntimeError):
    """Base error for batch supervision."""


class ReserveExhaustedError(SupervisorError):
    """The global valid target cannot be reached from the frozen pool."""


class RawDataConflictError(SupervisorError):
    """A raw sample directory exists but cannot be safely resumed."""


def _taskkill_image(process_name: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["taskkill", "/F", "/T", "/IM", process_name],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )


def _cleanup_cst_processes_on_start(config: dict[str, Any]) -> None:
    cst_config = config.get("cst", {})
    if not bool(cst_config.get("supervisor_cleanup_cst_processes_on_start", False)):
        return
    supervisor_log(config, "cleanup CST processes after start", console=True)
    if os.name != "nt":
        supervisor_log(
            config,
            "cleanup skipped: taskkill is only available on Windows",
            console=True,
        )
        return

    for process_name in cst_config["supervisor_cleanup_process_names"]:
        result = _taskkill_image(str(process_name))
        supervisor_log(
            config,
            f"taskkill image={process_name} returncode={result.returncode}",
            console=True,
        )
        if result.returncode not in (0, 128):
            detail = " ".join((result.stderr or result.stdout or "taskkill failed").split())
            raise SupervisorError(
                f"could not clean up CST process {process_name}: {detail}"
            )


@dataclass
class PlanScan:
    completed_ids: set[str]
    completed_by_a: dict[int, int]
    rejected_by_a: dict[int, int]
    pending_by_a: dict[int, int]
    conflicts: list[dict[str, str]]


class ConsoleProgress:
    """Breast-runner-style stage lines for long CST runs."""

    def __init__(self, config: dict[str, Any], width: int = 28) -> None:
        self.total = int(config["sampling"]["target_valid_total"])
        self.width = width
        self.started = time.monotonic()
        self.last_signature: tuple[int, str] | None = None

    def update(
        self,
        scan: PlanScan,
        status: str,
        live_completed_ids: set[str] | None = None,
    ) -> None:
        completed = len(scan.completed_ids.union(live_completed_ids or set()))
        completed = min(completed, self.total)
        fraction = completed / self.total if self.total else 1.0
        filled = min(self.width, int(self.width * fraction))
        bar = "#" * filled + "." * (self.width - filled)
        clean_status = " ".join(str(status).split())[:96]
        signature = (completed, clean_status)
        if signature == self.last_signature:
            return
        elapsed = time.monotonic() - self.started
        print(
            f"[{completed:5d}/{self.total} {bar} {fraction * 100:5.1f}% "
            f"{elapsed:7.1f}s] {clean_status}",
            flush=True,
        )
        self.last_signature = signature

    def newline(self) -> None:
        return None


def scan_plan(
    config: dict[str, Any],
    plan: pd.DataFrame,
    model_hash: str,
    experiment_hash: str,
) -> PlanScan:
    """Fast, metadata-based resume scan; it deliberately does not parse spectra."""
    paths = dataset_paths(config)
    schema = load_result_tree_schema(
        config,
        expected_model_sha256=model_hash,
        expected_experiment_sha256=experiment_hash,
    )
    states = candidate_states(config)
    completed_ids: set[str] = set()
    completed_by_a = {int(value): 0 for value in config["sampling"]["a_values"]}
    rejected_by_a = {int(value): 0 for value in config["sampling"]["a_values"]}
    pending_by_a = {int(value): 0 for value in config["sampling"]["a_values"]}
    conflicts: list[dict[str, str]] = []
    planned_ids = set(plan["candidate_id"].astype(str))

    conflicting_log_ids: set[str] = set()
    for event in read_simulation_events(config):
        candidate_id = str(event.get("candidate_id", "")).strip()
        event_experiment_hash = str(event.get("experiment_sha256", "")).strip()
        reason = ""
        if candidate_id and candidate_id not in planned_ids:
            reason = "simulation-log entry is not present in the frozen v2 candidate plan"
        elif event_experiment_hash and event_experiment_hash != experiment_hash:
            reason = "simulation-log entry has a different experiment_sha256"
        if candidate_id and reason and candidate_id not in conflicting_log_ids:
            conflicts.append(
                {
                    "candidate_id": candidate_id,
                    "reason": reason,
                }
            )
            conflicting_log_ids.add(candidate_id)

    if paths["staging"].is_dir():
        for item in paths["staging"].iterdir():
            candidate_id = item.name.split("_attempt", 1)[0]
            if "_attempt" not in item.name or candidate_id not in planned_ids:
                conflicts.append(
                    {
                        "candidate_id": item.name,
                        "reason": "staging entry is not present in the frozen v2 candidate plan",
                    }
                )

    if paths["raw"].is_dir():
        for item in paths["raw"].iterdir():
            if item.name not in planned_ids:
                conflicts.append(
                    {
                        "candidate_id": item.name,
                        "reason": "raw entry is not present in the frozen v2 candidate plan",
                    }
                )

    for record in plan.to_dict(orient="records"):
        row = _plain_row(record)
        candidate_id = str(row["candidate_id"])
        a_value = int(row["A"])
        raw_dir = paths["raw"] / candidate_id
        if raw_dir.exists():
            if schema is None:
                conflicts.append(
                    {
                        "candidate_id": candidate_id,
                        "reason": "raw sample exists but result-tree schema is missing",
                    }
                )
                continue
            complete, reason = fast_sample_complete(
                raw_dir,
                config,
                row,
                model_hash,
                experiment_hash,
                schema,
            )
            if complete:
                completed_ids.add(candidate_id)
                completed_by_a[a_value] += 1
                continue
            conflicts.append({"candidate_id": candidate_id, "reason": reason})
            continue

        state = states.get(candidate_id)
        if state and state.rejected:
            rejected_by_a[a_value] += 1
        else:
            pending_by_a[a_value] += 1

    return PlanScan(
        completed_ids=completed_ids,
        completed_by_a=completed_by_a,
        rejected_by_a=rejected_by_a,
        pending_by_a=pending_by_a,
        conflicts=conflicts,
    )


def mark_exhausted_candidates_rejected(
    config: dict[str, Any],
    plan: pd.DataFrame,
    completed_ids: set[str],
    experiment_hash: str,
    persist: bool,
) -> list[str]:
    states = candidate_states(config)
    maximum = int(config["cst"]["max_candidate_attempts"])
    runtime_hash = runtime_config_sha256(config)
    newly_rejected: list[str] = []
    for record in plan.to_dict(orient="records"):
        row = _plain_row(record)
        candidate_id = str(row["candidate_id"])
        state = states.get(candidate_id)
        if candidate_id in completed_ids or state is None:
            continue
        if state.attempts < maximum or state.rejected:
            continue
        newly_rejected.append(candidate_id)
        if persist:
            append_simulation_event(
                config,
                row,
                "rejected",
                attempt_number=state.attempts,
                experiment_hash=experiment_hash,
                runtime_hash=runtime_hash,
                reason=f"reached max_candidate_attempts={maximum}",
            )
    return newly_rejected


def select_next_chunk(
    config: dict[str, Any],
    plan: pd.DataFrame,
    scan: PlanScan,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    if scan.conflicts:
        first = scan.conflicts[0]
        raise RawDataConflictError(
            f"raw sample conflict: {first['candidate_id']}: {first['reason']}"
        )
    states = candidate_states(config)
    chunk_size = int(config["cst"]["child_chunk_size"])
    if limit is not None:
        chunk_size = min(chunk_size, max(0, int(limit)))
    if chunk_size <= 0:
        return []
    target = int(config["sampling"]["target_valid_total"])
    maximum = int(config["cst"]["max_candidate_attempts"])
    completed = len(scan.completed_ids)
    if completed >= target:
        return []
    needed = target - completed

    for role in ("main", "reserve"):
        runnable_rows = _runnable_rows(
            plan[plan["candidate_role"].astype(str) == role],
            scan.completed_ids,
            states,
            maximum,
        )
        if runnable_rows:
            return runnable_rows[: min(chunk_size, needed)]
    raise ReserveExhaustedError(
        f"frozen pool exhausted with {completed}/{target} strict-valid samples"
    )


def status_report(config: dict[str, Any]) -> dict[str, Any]:
    plan, metadata = validate_plan_files(config)
    model_hash = str(metadata["model_sha256"])
    experiment_hash = str(metadata["experiment_sha256"])
    scan = scan_plan(config, plan, model_hash, experiment_hash)
    states = candidate_states(config)
    return {
        "plan_rows": int(len(plan)),
        "model_sha256": model_hash,
        "experiment_sha256": experiment_hash,
        "completed_total": int(len(scan.completed_ids)),
        "target_valid_total": int(config["sampling"]["target_valid_total"]),
        "completed_by_a": scan.completed_by_a,
        "rejected_total": int(sum(scan.rejected_by_a.values())),
        "rejected_by_a": scan.rejected_by_a,
        "pending_total": int(sum(scan.pending_by_a.values())),
        "pending_by_a": scan.pending_by_a,
        "attempt_events": count_attempt_events(config),
        "solver_starts": count_solver_start_events(config),
        "infrastructure_errors": sum(state.infrastructure_errors for state in states.values()),
        "raw_conflicts": scan.conflicts,
        "result_tree_frozen": dataset_paths(config)["result_tree_schema"].exists(),
    }


def run_supervisor(
    config: dict[str, Any],
    limit: int | None = None,
    dry_run: bool = False,
) -> int:
    plan, metadata = validate_plan_files(config)
    model_hash = model_sha256(config)
    experiment_hash = experiment_sha256(config, model_hash=model_hash)
    if metadata.get("model_sha256") != model_hash:
        raise SupervisorError("current model hash differs from candidate plan")
    if metadata.get("experiment_sha256") != experiment_hash:
        raise SupervisorError("current experiment hash differs from candidate plan")

    if dry_run:
        scan = scan_plan(config, plan, model_hash, experiment_hash)
        chunk = select_next_chunk(config, plan, scan, limit=limit)
        print(json.dumps({"dry_run": True, "next_candidates": chunk}, ensure_ascii=False, indent=2))
        return EXIT_OK

    runtime_hash = runtime_config_sha256(config)
    launched = 0
    consecutive_infrastructure_failures = 0
    consecutive_resource_failures = 0
    pause_every = int(config["cst"]["pause_every_attempts"])
    pause_seconds = float(config["cst"]["pause_seconds"])
    resource_retry_pause_seconds = float(
        config["cst"].get("resource_retry_pause_seconds", 60)
    )
    resource_failure_limit = int(config["cst"].get("resource_failure_limit", 10))
    solver_starts_at_session_start = count_solver_start_events(config)
    next_pause_at = pause_every if pause_every > 0 else 0
    progress = ConsoleProgress(config)
    first_sample_gate = not dataset_paths(config)["result_tree_schema"].exists()
    cycle = 0
    scan_start_index = 0

    with DatasetRunLock(config, experiment_hash, runtime_hash):
        supervisor_log(
            config,
            "start "
            f"rows=1-{len(plan)}, "
            f"target_valid={int(config['sampling']['target_valid_total'])}, "
            f"chunk_size={int(config['cst']['child_chunk_size'])}, "
            f"child_timeout_minutes={config['cst'].get('child_timeout_minutes') or 'none'}, "
            f"child_stall_no_solver_minutes="
            f"{config['cst'].get('stall_no_solver_minutes') or 'none'}, "
            f"pause_every={pause_every}, pause_seconds={pause_seconds:g}s, "
            f"resource_retry_pause_seconds={resource_retry_pause_seconds:g}s, "
            f"resource_failure_limit={resource_failure_limit}",
            console=True,
        )
        _cleanup_cst_processes_on_start(config)
        while limit is None or launched < limit:
            cycle += 1
            supervisor_log(
                config,
                f"cycle={cycle} scan from row={scan_start_index + 1}",
                console=True,
            )
            scan = scan_plan(config, plan, model_hash, experiment_hash)
            mark_exhausted_candidates_rejected(
                config,
                plan,
                scan.completed_ids,
                experiment_hash,
                persist=True,
            )
            _find_resume_candidate_index(
                config,
                plan,
                scan,
                start_index=scan_start_index,
                phase="blocked scan",
            )
            runnable_index = _find_resume_candidate_index(
                config,
                plan,
                scan,
                start_index=scan_start_index,
                phase="scan",
            )
            remaining = None if limit is None else limit - launched
            selection_limit = 1 if first_sample_gate else remaining
            try:
                chunk = select_next_chunk(config, plan, scan, limit=selection_limit)
            except RawDataConflictError as exc:
                progress.newline()
                supervisor_log(config, f"STOP data conflict: {exc}", console=True)
                return EXIT_DATA_CONFLICT
            except ReserveExhaustedError as exc:
                progress.newline()
                supervisor_log(config, f"STOP reserve exhausted: {exc}", console=True)
                return EXIT_RESERVE_EXHAUSTED
            if not chunk:
                progress.newline()
                _print_completion_summary(config, scan)
                return EXIT_OK

            ids = [str(row["candidate_id"]) for row in chunk]
            launch_index = _candidate_plan_index(plan, ids[0])
            if runnable_index is not None and launch_index != runnable_index:
                raise SupervisorError(
                    "resume scan and global chunk selection disagree: "
                    f"scan row={runnable_index + 1}, launch row={launch_index + 1}"
                )
            supervisor_log(
                config,
                f"cycle={cycle}, launch {ids[0]}, "
                f"start={launch_index}, limit={len(chunk)}",
                console=True,
            )
            return_code = _run_child_process(config, ids, progress=progress, scan=scan)
            if return_code == EXIT_RESOURCE_EXHAUSTED:
                consecutive_resource_failures += 1
                progress.newline()
                if consecutive_resource_failures >= resource_failure_limit:
                    supervisor_log(
                        config,
                        "STOP resource exhausted after "
                        f"{consecutive_resource_failures} consecutive failures",
                        console=True,
                    )
                    return EXIT_RESOURCE_EXHAUSTED
                supervisor_log(
                    config,
                    "resource exhausted "
                    f"({consecutive_resource_failures}/{resource_failure_limit}); "
                    f"auto-resume in {resource_retry_pause_seconds:g}s",
                    console=True,
                )
                scan_start_index = 0
                time.sleep(resource_retry_pause_seconds)
                continue
            if first_sample_gate and return_code != EXIT_OK:
                progress.newline()
                supervisor_log(
                    config,
                    "STOP first-sample gate: the initial CST child failed; "
                    "review diagnostics before resuming the full dataset",
                    console=True,
                )
                return return_code
            if return_code == EXIT_INFRASTRUCTURE:
                consecutive_infrastructure_failures += 1
                progress.newline()
                supervisor_log(
                    config,
                    "child reported infrastructure failure "
                    f"({consecutive_infrastructure_failures}/"
                    f"{int(config['cst']['infrastructure_failure_limit'])})",
                    console=True,
                )
                if consecutive_infrastructure_failures >= int(
                    config["cst"]["infrastructure_failure_limit"]
                ):
                    return EXIT_INFRASTRUCTURE
            elif return_code != 0:
                consecutive_infrastructure_failures += 1
                progress.newline()
                supervisor_log(
                    config,
                    f"child exited unexpectedly with code {return_code}",
                    console=True,
                )
                if consecutive_infrastructure_failures >= int(
                    config["cst"]["infrastructure_failure_limit"]
                ):
                    return EXIT_INFRASTRUCTURE
            else:
                consecutive_infrastructure_failures = 0
                consecutive_resource_failures = 0
                launched += len(chunk)
                scan_start_index = launch_index

            if first_sample_gate:
                if not dataset_paths(config)["result_tree_schema"].exists():
                    progress.newline()
                    supervisor_log(
                        config,
                        "STOP first-sample gate: no strict-valid sample was produced; "
                        "review diagnostics before resuming the full dataset",
                        console=True,
                    )
                    return EXIT_FIRST_SAMPLE_FAILED
                progress.newline()
                supervisor_log(
                    config,
                    "first sample passed strict QA; result-tree schema frozen; "
                    "continuing the supervised dataset",
                    console=True,
                )
                first_sample_gate = False

            solver_starts_this_session = (
                count_solver_start_events(config) - solver_starts_at_session_start
            )
            while next_pause_at > 0 and solver_starts_this_session >= next_pause_at:
                progress.newline()
                supervisor_log(
                    config,
                    "safety pause after "
                    f"{solver_starts_this_session} solver starts: {pause_seconds:g}s",
                    console=True,
                )
                time.sleep(pause_seconds)
                next_pause_at += pause_every
    return EXIT_OK


def _run_child_process(
    config: dict[str, Any],
    candidate_ids: list[str],
    progress: ConsoleProgress | None = None,
    scan: PlanScan | None = None,
) -> int:
    project_root = Path(config["_project_root"])
    entrypoint = project_root / "run_dataset.py"
    config_path = str(config["_config_paths"][-1])
    command = [
        sys.executable,
        str(entrypoint),
        "_child",
        "--config",
        config_path,
    ]
    for candidate_id in candidate_ids:
        command.extend(["--candidate-id", candidate_id])
    job = WindowsKillOnCloseJob()
    # Match the proven oral/breast controller behavior: keep the child in the
    # same console group so Ctrl+C reaches both supervisor and child. The Job
    # Object below additionally covers an abrupt IDE stop/parent termination.
    try:
        process = subprocess.Popen(command, cwd=str(project_root))
    except BaseException:
        job.close()
        raise
    try:
        job.assign(process)
    except WindowsJobError:
        _terminate_child_tree(process)
        job.close()
        raise
    watchdog_poll_seconds = max(
        1.0,
        float(config["cst"].get("watchdog_poll_seconds", 15)),
    )
    progress_refresh_seconds = max(
        0.5,
        float(config["cst"].get("progress_refresh_seconds", 2)),
    )
    timeout_minutes = float(config["cst"].get("child_timeout_minutes", 0))
    no_solver_minutes = float(config["cst"].get("stall_no_solver_minutes", 0))
    solver_name = str(config["cst"].get("solver_process_name", ""))
    started = time.monotonic()
    saw_solver = False
    last_event_signature = _event_signature(_latest_chunk_event(config, candidate_ids))
    live_completed_ids: set[str] = set()
    raw_root = dataset_paths(config)["raw"]
    next_watchdog_check = started
    process_snapshot_supported = True

    try:
        while True:
            event = _latest_chunk_event(config, candidate_ids)
            signature = _event_signature(event)
            if progress is not None and scan is not None:
                live_completed_ids.update(
                    candidate_id
                    for candidate_id in candidate_ids
                    if candidate_id not in scan.completed_ids
                    and (raw_root / candidate_id).is_dir()
                )
            if progress is not None and scan is not None and signature != last_event_signature:
                if event is not None and event.get("status") == "ok":
                    live_completed_ids.add(str(event.get("candidate_id", "")))
                progress.update(
                    scan,
                    _event_status_text(event),
                    live_completed_ids=live_completed_ids,
                )
                last_event_signature = signature
            return_code = process.poll()
            if return_code is not None:
                return int(return_code)
            elapsed = time.monotonic() - started
            if (
                os.name == "nt"
                and solver_name
                and process_snapshot_supported
                and time.monotonic() >= next_watchdog_check
            ):
                descendants = _windows_descendant_processes(process.pid)
                snapshot_ok = descendants is not None
                if descendants is None:
                    process_snapshot_supported = False
                else:
                    saw_solver = saw_solver or any(
                        str(item.get("Name", "")).lower() == solver_name.lower()
                        for item in descendants
                    )
                    next_watchdog_check = time.monotonic() + watchdog_poll_seconds
                if (
                    snapshot_ok
                    and no_solver_minutes > 0
                    and not saw_solver
                    and elapsed > no_solver_minutes * 60
                ):
                    _terminate_child_tree(process)
                    return EXIT_INFRASTRUCTURE
            if timeout_minutes > 0 and elapsed > timeout_minutes * 60:
                _terminate_child_tree(process)
                return EXIT_INFRASTRUCTURE
            time.sleep(progress_refresh_seconds)
    except KeyboardInterrupt:
        if progress is not None:
            progress.newline()
        supervisor_log(
            config,
            f"interrupt received; terminating child process tree pid={process.pid}",
            console=True,
        )
        _terminate_child_tree(process)
        raise
    finally:
        # On normal completion this is harmless. If the supervisor is killed
        # abruptly, Windows closes this handle and kills the whole child tree.
        job.close()


def _latest_chunk_event(
    config: dict[str, Any],
    candidate_ids: list[str],
) -> dict[str, str] | None:
    candidate_set = set(candidate_ids)
    for event in reversed(read_simulation_events(config)):
        if str(event.get("candidate_id", "")) in candidate_set:
            return event
    return None


def _event_signature(event: dict[str, str] | None) -> tuple[str, str, str, str] | None:
    if event is None:
        return None
    return (
        str(event.get("timestamp", "")),
        str(event.get("candidate_id", "")),
        str(event.get("attempt_number", "")),
        str(event.get("status", "")),
    )


def _event_status_text(event: dict[str, str] | None) -> str:
    if event is None:
        return "waiting for child"
    candidate_id = str(event.get("candidate_id", ""))
    attempt = str(event.get("attempt_number", ""))
    status = str(event.get("status", ""))
    labels = {
        "attempt_start": "prepare output folder",
        "open_project": "open isolated CST project",
        "set_parameters": "set six parameters",
        "set_frequency": "set frequency sweep",
        "solver_start": "solve CST",
        "export_results": "export H/E probe spectra",
        "validate_results": "validate 31x2 fields",
        "ok": "ok",
        "sample_error": "sample failed",
        "infrastructure_error": "infrastructure error",
        "rejected": "rejected",
    }
    label = labels.get(status, status or "working")
    detail = " ".join(str(event.get("error", "")).split())
    suffix = f" | {detail[:46]}" if detail else ""
    attempt_text = f" (attempt {attempt})" if attempt and status in {
        "sample_error",
        "infrastructure_error",
        "rejected",
    } else ""
    return f"{candidate_id} | {label}{attempt_text}{suffix}"


def _print_completion_summary(config: dict[str, Any], scan: PlanScan) -> None:
    states = candidate_states(config)
    attempted = len(
        {
            str(event.get("candidate_id", ""))
            for event in read_simulation_events(config)
            if event.get("status") == "attempt_start" and event.get("candidate_id")
        }
    )
    rejected = sum(1 for state in states.values() if state.rejected)
    completed = len(scan.completed_ids)
    distribution = " ".join(
        f"A{value}={int(scan.completed_by_a[value])}"
        for value in sorted(scan.completed_by_a)
    )
    lines = [
        f"Completed: valid={completed}, attempted={attempted}, rejected={rejected}",
        f"A distribution: {distribution}",
        f"Output: {dataset_paths(config)['root']}",
    ]
    for line in lines:
        print(line, flush=True)
        supervisor_log(config, line)


def _windows_descendant_processes(root_pid: int) -> list[dict[str, Any]] | None:
    command = (
        "Get-CimInstance Win32_Process | "
        "Select-Object ProcessId,ParentProcessId,Name | ConvertTo-Json -Compress"
    )
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", command],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=20,
            check=False,
        )
        if result.returncode != 0:
            return None
        payload = json.loads(result.stdout or "[]")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    processes = payload if isinstance(payload, list) else [payload]
    descendants: list[dict[str, Any]] = []
    frontier = {int(root_pid)}
    while frontier:
        children = [
            item
            for item in processes
            if int(item.get("ParentProcessId", -1)) in frontier
        ]
        if not children:
            break
        descendants.extend(children)
        frontier = {int(item["ProcessId"]) for item in children}
    return descendants


def _terminate_child_tree(process: subprocess.Popen[Any]) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        process.terminate()
    try:
        process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        process.kill()


def _find_resume_candidate_index(
    config: dict[str, Any],
    plan: pd.DataFrame,
    scan: PlanScan,
    start_index: int,
    phase: str,
) -> int | None:
    """Find the first globally runnable row while reporting resume milestones."""
    if isinstance(plan, pd.DataFrame):
        raw_records = plan.sort_values("sobol_index").to_dict(orient="records")
    else:
        raw_records = sorted(plan, key=lambda row: int(row["sobol_index"]))
    records = [_plain_row(record) for record in raw_records]
    start = max(0, int(start_index))
    log_every = max(
        0,
        int(config.get("cst", {}).get("supervisor_scan_log_every", 100) or 0),
    )
    maximum = int(config["cst"]["max_candidate_attempts"])
    states = candidate_states(config)

    for index in range(start, len(records)):
        if log_every and index > start and (index - start) % log_every == 0:
            supervisor_log(
                config,
                f"{phase} checked through row={index + 1}",
                console=True,
            )
        candidate_id = str(records[index]["candidate_id"])
        if candidate_id in scan.completed_ids:
            continue
        state = states.get(candidate_id)
        if state and (state.rejected or state.attempts >= maximum):
            continue
        supervisor_log(
            config,
            f"{phase} completed through row={index + 1}",
            console=True,
        )
        return index

    if records and start < len(records):
        supervisor_log(
            config,
            f"{phase} completed through row={len(records)}",
            console=True,
        )
    return None


def _candidate_plan_index(plan: pd.DataFrame, candidate_id: str) -> int:
    if isinstance(plan, pd.DataFrame):
        records = plan.sort_values("sobol_index").to_dict(orient="records")
    else:
        records = sorted(plan, key=lambda row: int(row["sobol_index"]))
    for index, record in enumerate(records):
        if str(record["candidate_id"]) == candidate_id:
            return index
    raise SupervisorError(f"selected candidate is not in the frozen plan: {candidate_id}")


def _runnable_rows(
    frame: pd.DataFrame,
    completed_ids: set[str],
    states: dict[str, Any],
    maximum: int,
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for record in frame.sort_values("sobol_index").to_dict(orient="records"):
        row = _plain_row(record)
        candidate_id = str(row["candidate_id"])
        if candidate_id in completed_ids:
            continue
        state = states.get(candidate_id)
        if state and (state.rejected or state.attempts >= maximum):
            continue
        result.append(row)
    return result


def _plain_row(row: dict[str, Any]) -> dict[str, Any]:
    plain: dict[str, Any] = {}
    for key, value in row.items():
        if hasattr(value, "item"):
            value = value.item()
        plain[str(key)] = value
    return plain
