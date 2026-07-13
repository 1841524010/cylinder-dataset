from __future__ import annotations

import pytest

from cylinder_coil_dataset.config import experiment_sha256, model_sha256
from cylinder_coil_dataset.cst_runner import CSTBatchRunner, classify_exception
from cylinder_coil_dataset.quality import QualityError


class FakeModel3D:
    def __init__(self) -> None:
        self.calls: list[tuple[str, float]] = []

    def StoreDoubleParameter(self, name: str, value: float) -> None:  # noqa: N802 - CST API spelling.
        self.calls.append((name, value))


class FakeMWS:
    def __init__(self) -> None:
        self.model3d = FakeModel3D()


def test_cst_parameters_use_frozen_order_and_capacitance_units(test_config: dict) -> None:
    model_hash = model_sha256(test_config)
    runner = CSTBatchRunner(test_config, model_hash, experiment_sha256(test_config, model_hash))
    runner.mws = FakeMWS()
    row = {"R": 100.0, "A": 8, "H": 250.0, "L": 35.0, "C": 100.0, "dc": 0.45}
    dataset, cst = runner._set_parameters(row)
    assert [name for name, _ in runner.mws.model3d.calls] == ["R", "A", "H", "L", "C", "dc"]
    assert cst["C"] == pytest.approx(100.0e-12)
    assert dataset["C"] == 100.0


def test_quality_errors_remain_candidate_specific() -> None:
    error = QualityError("bad grid")
    assert classify_exception(error) is error
