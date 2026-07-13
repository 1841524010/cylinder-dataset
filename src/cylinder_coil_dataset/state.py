from __future__ import annotations

import csv
import json
import os
import socket
import subprocess
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import dataset_paths


LOG_FIELDS = [
    "timestamp",
    "candidate_id",
    "A",
    "sobol_index",
    "candidate_role",
    "attempt_number",
    "status",
    "error_type",
    "error",
    "experiment_sha256",
    "runtime_config_sha256",
    "reason",
]


@dataclass
class CandidateState:
    attempts: int = 0
    rejected: bool = False
    completed: bool = False
    last_status: str = ""
    last_error: str = ""
    infrastructure_errors: int = 0


class DatasetLockError(RuntimeError):
    """Raised when another supervisor owns the dataset write lock."""


def append_simulation_event(
    config: dict[str, Any],
    row: dict[str, Any],
    status: str,
    attempt_number: int | None = None,
    error_type: str = "",
    error: str = "",
    experiment_hash: str = "",
    runtime_hash: str = "",
    reason: str = "",
) -> None:
    path = dataset_paths(config)["simulation_log"]
    path.parent.mkdir(parents=True, exist_ok=True)
    exists = path.exists() and path.stat().st_size > 0
    payload = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "candidate_id": str(row.get("candidate_id", "")),
        "A": row.get("A", ""),
        "sobol_index": row.get("sobol_index", ""),
        "candidate_role": row.get("candidate_role", ""),
        "attempt_number": "" if attempt_number is None else int(attempt_number),
        "status": status,
        "error_type": error_type,
        "error": " ".join(str(error).split()),
        "experiment_sha256": experiment_hash,
        "runtime_config_sha256": runtime_hash,
        "reason": " ".join(str(reason).split()),
    }
    with path.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=LOG_FIELDS)
        if not exists:
            writer.writeheader()
        writer.writerow(payload)
        handle.flush()
        os.fsync(handle.fileno())


def read_simulation_events(config: dict[str, Any]) -> list[dict[str, str]]:
    path = dataset_paths(config)["simulation_log"]
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def candidate_states(config: dict[str, Any]) -> dict[str, CandidateState]:
    states: dict[str, CandidateState] = {}
    active_attempts: set[str] = set()
    for event in read_simulation_events(config):
        candidate_id = str(event.get("candidate_id", ""))
        if not candidate_id:
            continue
        state = states.setdefault(candidate_id, CandidateState())
        status = str(event.get("status", ""))
        state.last_status = status
        state.last_error = str(event.get("error", ""))
        if status == "attempt_start":
            # A new attempt after an unterminated one proves that the previous
            # child was interrupted or killed. It is not a sample failure.
            if candidate_id in active_attempts:
                state.attempts = max(0, state.attempts - 1)
            state.attempts += 1
            active_attempts.add(candidate_id)
        elif status == "ok":
            state.completed = True
            state.rejected = False
            state.infrastructure_errors = 0
            active_attempts.discard(candidate_id)
        elif status == "sample_error":
            active_attempts.discard(candidate_id)
        elif status == "rejected":
            state.rejected = True
            active_attempts.discard(candidate_id)
        elif status == "reopened":
            state.attempts = 0
            state.rejected = False
            state.completed = False
            state.infrastructure_errors = 0
            active_attempts.discard(candidate_id)
        elif status == "infrastructure_error":
            # Infrastructure failures do not consume a candidate's retry quota.
            # The immediately preceding attempt_start remains useful for global
            # pause accounting, but not for persistent candidate rejection.
            state.attempts = max(0, state.attempts - 1)
            state.infrastructure_errors += 1
            active_attempts.discard(candidate_id)
        elif status == "interrupted":
            state.attempts = max(0, state.attempts - 1)
            active_attempts.discard(candidate_id)

    # An abrupt IDE stop cannot append an "interrupted" event. A trailing
    # attempt_start/solver_start is therefore treated as an interrupted attempt
    # when rebuilding persistent state on resume.
    for candidate_id in active_attempts:
        states[candidate_id].attempts = max(0, states[candidate_id].attempts - 1)
    return states


def count_attempt_events(config: dict[str, Any]) -> int:
    return sum(1 for row in read_simulation_events(config) if row.get("status") == "attempt_start")


def count_solver_start_events(config: dict[str, Any]) -> int:
    return sum(1 for row in read_simulation_events(config) if row.get("status") == "solver_start")


def supervisor_log(config: dict[str, Any], message: str, console: bool = False) -> None:
    path = dataset_paths(config)["supervisor_log"]
    path.parent.mkdir(parents=True, exist_ok=True)
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} | {message}"
    if console:
        print(f"Supervisor: {line}", flush=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


class DatasetRunLock:
    def __init__(
        self,
        config: dict[str, Any],
        experiment_hash: str,
        runtime_hash: str,
    ) -> None:
        self.path = dataset_paths(config)["run_lock"]
        self.experiment_hash = experiment_hash
        self.runtime_hash = runtime_hash
        self.token = uuid.uuid4().hex
        self.acquired = False

    def __enter__(self) -> "DatasetRunLock":
        self.acquire()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.release()

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": "cylinder_simulate_lock_v1",
            "token": self.token,
            "pid": os.getpid(),
            "hostname": socket.gethostname(),
            "started_at": datetime.now(timezone.utc).isoformat(),
            "experiment_sha256": self.experiment_hash,
            "runtime_config_sha256": self.runtime_hash,
        }
        for _ in range(2):
            try:
                descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                existing = _read_lock(self.path)
                if _lock_is_active(existing):
                    raise DatasetLockError(
                        f"another simulate process owns {self.path}: "
                        f"host={existing.get('hostname')} pid={existing.get('pid')}"
                    )
                self.path.unlink(missing_ok=True)
                continue
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            self.acquired = True
            return
        raise DatasetLockError(f"could not acquire dataset run lock: {self.path}")

    def release(self) -> None:
        if not self.acquired:
            return
        try:
            existing = _read_lock(self.path)
            if existing.get("token") == self.token:
                self.path.unlink(missing_ok=True)
        finally:
            self.acquired = False


def atomic_write_json(path: str | Path, payload: Any) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f".{target.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    temp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temp, target)


def _read_lock(path: Path) -> dict[str, Any]:
    try:
        with path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
        return payload if isinstance(payload, dict) else {}
    except (OSError, ValueError):
        return {}


def _lock_is_active(payload: dict[str, Any]) -> bool:
    if not payload:
        return False
    hostname = str(payload.get("hostname", ""))
    if hostname and hostname.lower() != socket.gethostname().lower():
        return True
    try:
        pid = int(payload["pid"])
    except (KeyError, TypeError, ValueError):
        return False
    return _pid_exists(pid)


def _pid_exists(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
        )
        return str(pid) in result.stdout and "No tasks are running" not in result.stdout
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True
