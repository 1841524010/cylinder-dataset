from __future__ import annotations

import numpy as np
import pytest

from cylinder_coil_dataset.sampling import PlanError, generate_candidate_plan
from cylinder_coil_dataset.state import append_simulation_event


def test_sobol_plan_is_deterministic_and_respects_bounds(test_config: dict) -> None:
    first, first_metadata = generate_candidate_plan(test_config)
    second, second_metadata = generate_candidate_plan(test_config, force=True)

    assert len(first) == 4 * 4096
    assert first_metadata["plan_sha256"] == second_metadata["plan_sha256"]
    assert first.equals(second)
    assert first.groupby("A").size().to_dict() == {4: 4096, 8: 4096, 12: 4096, 16: 4096}
    assert first[first["candidate_role"] == "main"].groupby("A").size().eq(3000).all()
    assert first[first["candidate_role"] == "reserve"].groupby("A").size().eq(1096).all()
    assert np.allclose(first["H"].to_numpy(), first["R"].to_numpy() * first["rho"].to_numpy())
    assert first["H"].between(80.0, 500.0).all()
    assert first["C"].between(5.0, 210.0).all()
    assert first.iloc[0]["candidate_id"] == "A04_sobol_0000"
    assert first.iloc[4096]["candidate_id"] == "A08_sobol_0000"


def test_plan_cannot_be_replaced_after_run_state_exists(test_config: dict) -> None:
    plan, _ = generate_candidate_plan(test_config)
    append_simulation_event(
        test_config,
        plan.iloc[0].to_dict(),
        "attempt_start",
        attempt_number=1,
    )
    with pytest.raises(PlanError, match="raw data or run state"):
        generate_candidate_plan(test_config, force=True)
