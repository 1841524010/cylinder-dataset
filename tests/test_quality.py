from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from cylinder_coil_dataset.parsing import read_probe_file
from cylinder_coil_dataset.quality import (
    QualityError,
    select_result_tree_items,
    strict_validate_sample,
)


def _tree_items() -> list[str]:
    items: list[str] = []
    for index in range(1, 32):
        items.append(f"0D/1D Results\\Probes\\H-Field\\H_{index:03d} (Abs)")
        items.append(f"0D/1D Results\\Probes\\E-Field\\E_{index:03d} (Abs)")
    items.extend(
        [
            "0D/1D Results\\Probes\\H-Field\\H_001 (X)",
            "0D/1D Results\\Probes\\E-Field\\E_001 (Re)",
        ]
    )
    return items


def _write_valid_sample(root: Path, config: dict) -> None:
    frequency = np.linspace(0.0, 200.0, 2001)
    for field_name, prefix in (("h", "H"), ("e", "E")):
        template = config["outputs"]["fields"][field_name]["output_template"]
        for index in range(1, 32):
            path = root / template.format(index=index, index03=f"{index:03d}")
            path.parent.mkdir(parents=True, exist_ok=True)
            base = np.sin(frequency / 20.0) if field_name == "h" else np.cos(frequency / 25.0)
            values = base + index * 0.001
            np.savetxt(path, np.column_stack((frequency, values)), fmt="%.10g\t%.17g")
        selected = select_result_tree_items(_tree_items(), field_name, config)
        (root / f"selected_{field_name}_tree_items.txt").write_text(
            "\n".join(selected) + "\n",
            encoding="utf-8",
        )


def test_result_tree_selects_exact_abs_items(test_config: dict) -> None:
    assert len(select_result_tree_items(_tree_items(), "h", test_config)) == 31
    assert len(select_result_tree_items(_tree_items(), "e", test_config)) == 31


def test_strict_sample_qa_accepts_62_exact_spectra(test_config: dict, tmp_path: Path) -> None:
    sample = tmp_path / "sample"
    _write_valid_sample(sample, test_config)
    qa = strict_validate_sample(sample, test_config)
    assert qa["output_dim"] == 62 * 2001
    assert len(qa["files"]) == 62


def test_frequency_axis_mismatch_is_rejected(test_config: dict, tmp_path: Path) -> None:
    path = tmp_path / "bad.txt"
    frequency = np.linspace(0.0, 200.0, 2001)
    frequency[100] += 0.01
    np.savetxt(path, np.column_stack((frequency, np.ones_like(frequency))))
    with pytest.raises(ValueError, match="frequency max error"):
        read_probe_file(path, test_config["frequency"])


def test_non_finite_frequency_axis_is_rejected(test_config: dict, tmp_path: Path) -> None:
    path = tmp_path / "nan_frequency.txt"
    frequency = np.linspace(0.0, 200.0, 2001)
    frequency[100] = np.nan
    np.savetxt(path, np.column_stack((frequency, np.ones_like(frequency))))
    with pytest.raises(ValueError, match="contains NaN or Inf"):
        read_probe_file(path, test_config["frequency"])


def test_forbidden_tree_component_does_not_fill_missing_abs(test_config: dict) -> None:
    items = _tree_items()
    items.remove("0D/1D Results\\Probes\\H-Field\\H_031 (Abs)")
    with pytest.raises(QualityError, match="expected exactly 31"):
        select_result_tree_items(items, "h", test_config)


def test_strict_metadata_tracks_all_six_sobol_coordinates(
    test_config: dict,
    tmp_path: Path,
) -> None:
    sample = tmp_path / "sample"
    _write_valid_sample(sample, test_config)
    row = {
        "candidate_id": "sample_000001",
        "candidate_role": "main",
        "sobol_seed": 42,
        "sobol_index": 0,
        "u_R": 0.1,
        "u_A": 0.2,
        "u_rho": 0.3,
        "u_L": 0.4,
        "u_C": 0.5,
        "u_dc": 0.6,
        "R": 100.0,
        "A": 4,
        "H": 200.0,
        "L": 30.0,
        "C": 50.0,
        "dc": 0.45,
    }
    metadata = {
        "schema_version": "cylinder_sample_v2",
        "status": "valid",
        "candidate_id": row["candidate_id"],
        "sample_id": row["candidate_id"],
        "candidate_role": row["candidate_role"],
        "model_sha256": "model-hash",
        "experiment_sha256": "experiment-hash",
        "sobol": {
            "seed": row["sobol_seed"],
            "index": row["sobol_index"],
            "unit_coordinates": {
                name: row[name]
                for name in ("u_R", "u_A", "u_rho", "u_L", "u_C", "u_dc")
            },
        },
        "parameters_dataset": {
            name: row[name]
            for name in ("R", "A", "H", "L", "C", "dc")
        },
    }
    metadata_path = sample / "metadata.json"
    metadata_path.write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    strict_validate_sample(
        sample,
        test_config,
        plan_row=row,
        require_metadata=True,
        expected_model_sha256="model-hash",
        expected_experiment_sha256="experiment-hash",
    )

    metadata["sobol"]["unit_coordinates"]["u_A"] = 0.25
    metadata_path.write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(QualityError, match="metadata u_A=.*differs from plan"):
        strict_validate_sample(
            sample,
            test_config,
            plan_row=row,
            require_metadata=True,
            expected_model_sha256="model-hash",
            expected_experiment_sha256="experiment-hash",
        )
