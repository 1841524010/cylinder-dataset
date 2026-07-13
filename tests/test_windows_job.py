from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from cylinder_coil_dataset.windows_job import WindowsKillOnCloseJob


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object test")
def test_closing_job_terminates_assigned_child() -> None:
    job = WindowsKillOnCloseJob()
    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        job.assign(process)
        started = time.monotonic()
        job.close()
        process.wait(timeout=10)
        assert time.monotonic() - started < 5.0
    finally:
        job.close()
        if process.poll() is None:
            process.kill()


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object test")
def test_abrupt_owner_exit_terminates_assigned_child() -> None:
    project_root = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    env["PYTHONPATH"] = str(project_root / "src") + os.pathsep + env.get("PYTHONPATH", "")
    owner_code = """
import subprocess
import sys
import time
from cylinder_coil_dataset.windows_job import WindowsKillOnCloseJob

job = WindowsKillOnCloseJob()
child = subprocess.Popen(
    [sys.executable, "-c", "import time; time.sleep(60)"],
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)
job.assign(child)
print(child.pid, flush=True)
time.sleep(60)
"""
    owner = subprocess.Popen(
        [sys.executable, "-c", owner_code],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    child_pid = 0
    try:
        assert owner.stdout is not None
        child_pid = int(owner.stdout.readline().strip())
        owner.kill()
        owner.wait(timeout=10)

        for _ in range(50):
            if not _pid_exists(child_pid):
                break
            time.sleep(0.1)
        assert not _pid_exists(child_pid)
    finally:
        if owner.poll() is None:
            owner.kill()
        if child_pid and _pid_exists(child_pid):
            subprocess.run(
                ["taskkill", "/PID", str(child_pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )


def _pid_exists(pid: int) -> bool:
    result = subprocess.run(
        ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )
    return str(pid) in result.stdout and "No tasks are running" not in result.stdout
