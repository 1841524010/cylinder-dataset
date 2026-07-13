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
