from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest
import yaml


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from cylinder_coil_dataset.config import load_config  # noqa: E402


@pytest.fixture()
def test_config(tmp_path: Path) -> dict:
    project = tmp_path / "project"
    configs = project / "configs"
    configs.mkdir(parents=True)
    shutil.copy2(PROJECT_ROOT / "configs" / "dataset.yaml", configs / "dataset.yaml")
    (project / "cylinder.cst").write_bytes(b"test-cst-model-v1")
    override = {
        "dataset": {"root_dir": str(tmp_path / "dataset")},
        "cst": {
            "template_path": str(project / "cylinder.cst"),
            "runtime_dir": str(tmp_path / "runtime"),
            "python_api_path": None,
            "watchdog_poll_seconds": 1,
        },
    }
    local_path = configs / "dataset.local.yaml"
    local_path.write_text(
        yaml.safe_dump(override, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return load_config(local_path)
