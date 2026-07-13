from __future__ import annotations

import pytest

from cylinder_coil_dataset.config import experiment_sha256, model_sha256
from cylinder_coil_dataset.cst_runner import (
    CSTBatchRunner,
    ResourceExhaustedError,
    classify_exception,
)
from cylinder_coil_dataset.quality import QualityError


class FakeModel3D:
    def __init__(self) -> None:
        self.calls: list[tuple[str, float]] = []
        self.vba_scripts: list[str] = []
        self.history: list[tuple[str, str]] = []

    def StoreDoubleParameter(self, name: str, value: float) -> None:  # noqa: N802 - CST API spelling.
        self.calls.append((name, value))

    def _execute_vba_code(self, script: str) -> None:
        self.vba_scripts.append(script)

    def add_to_history(self, label: str, script: str) -> None:
        self.history.append((label, script))


class FakeSchematic:
    @staticmethod
    def execute_vba_code(_script: str) -> None:
        raise AssertionError("3D solver settings must not run in schematic context")


class FakeMWS:
    def __init__(self) -> None:
        self.model3d = FakeModel3D()
        self.schematic = FakeSchematic()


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


def test_not_enough_memory_is_fatal_infrastructure_error() -> None:
    error = RuntimeError("Could not compute preconditioner. Not enough memory.")
    assert isinstance(classify_exception(error), ResourceExhaustedError)


def test_solver_vba_runs_in_model3d_context(test_config: dict) -> None:
    model_hash = model_sha256(test_config)
    runner = CSTBatchRunner(test_config, model_hash, experiment_sha256(test_config, model_hash))
    runner.mws = FakeMWS()

    runner._set_frequency_range()

    assert len(runner.mws.model3d.history) == 1
    assert ".SetNumberOfResultDataSamples 2001" in runner.mws.model3d.history[0][1]

    runner._update_probe_interpolation_settings()

    assert len(runner.mws.model3d.vba_scripts) == 1
    assert '.UpdateInterpolationSettings "1D Results/Probes"' in runner.mws.model3d.vba_scripts[0]
