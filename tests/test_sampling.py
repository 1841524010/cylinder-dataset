from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from cylinder_coil_dataset.sampling import (
    PlanError,
    generate_candidate_plan,
    validate_candidate_plan,
    validate_plan_files,
)
from cylinder_coil_dataset.state import append_simulation_event


def test_joint_sobol_plan_is_deterministic_and_respects_bounds(test_config: dict) -> None:
    first, first_metadata = generate_candidate_plan(test_config)
    second, second_metadata = generate_candidate_plan(test_config, force=True)

    assert len(first) == 16384
    assert first_metadata["plan_sha256"] == second_metadata["plan_sha256"]
    assert first.equals(second)
    assert first_metadata["schema_version"] == "cylinder_candidate_plan_v2"
    assert first_metadata["sobol_seed"] == 42
    assert first_metadata["target_valid_total"] == 12000
    assert first.groupby("A").size().to_dict() == {4: 4096, 8: 4096, 12: 4096, 16: 4096}
    assert (first.iloc[:12000]["candidate_role"] == "main").all()
    assert (first.iloc[12000:]["candidate_role"] == "reserve").all()
    assert np.allclose(first["H"].to_numpy(), first["R"].to_numpy() * first["rho"].to_numpy())
    assert first["H"].between(80.0, 500.0).all()
    assert first["C"].between(5.0, 210.0).all()
    assert first.iloc[0]["candidate_id"] == "sample_000001"
    assert first.iloc[-1]["candidate_id"] == "sample_016384"

    a_values = np.asarray([4, 8, 12, 16])
    expected_a = a_values[np.floor(first["u_A"].to_numpy() * 4).astype(int)]
    assert np.array_equal(first["A"].to_numpy(dtype=int), expected_a)


def test_saved_plan_round_trips_through_public_validator(test_config: dict) -> None:
    generated, generated_metadata = generate_candidate_plan(test_config)

    loaded, loaded_metadata = validate_plan_files(test_config)

    assert loaded.equals(generated)
    assert loaded_metadata["plan_sha256"] == generated_metadata["plan_sha256"]


def test_plan_validation_rejects_changed_joint_coordinate(test_config: dict) -> None:
    plan, _ = generate_candidate_plan(test_config)
    changed = plan.copy()
    changed.loc[0, "u_A"] = changed.loc[1, "u_A"]
    with pytest.raises(PlanError, match="Sobol unit coordinates"):
        validate_candidate_plan(changed, test_config)


def test_plan_cannot_be_replaced_after_run_state_exists(test_config: dict) -> None:
    plan, _ = generate_candidate_plan(test_config)
    append_simulation_event(
        test_config,
        plan.iloc[0].to_dict(),
        "attempt_start",
        attempt_number=1,
    )
    with pytest.raises(PlanError, match="raw data, staging data, or run state"):
        generate_candidate_plan(test_config, force=True)


def test_v1_plan_metadata_is_rejected_without_modifying_artifacts(test_config: dict) -> None:
    _, metadata = generate_candidate_plan(test_config)
    metadata_path = Path(test_config["dataset"]["root_dir"]) / "plans" / "plan_metadata.json"
    original_plan = (metadata_path.parent / "candidate_plan.csv").read_bytes()
    metadata["schema_version"] = "cylinder_candidate_plan_v1"
    metadata_path.write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    with pytest.raises(PlanError, match="incompatible candidate plan schema"):
        validate_plan_files(test_config)

    assert (metadata_path.parent / "candidate_plan.csv").read_bytes() == original_plan
