from __future__ import annotations

from copy import deepcopy

import pytest

from cylinder_coil_dataset.config import (
    ConfigError,
    experiment_sha256,
    model_sha256,
    runtime_config_sha256,
    validate_config,
)


def test_approved_parameter_and_frequency_contract(test_config: dict) -> None:
    validate_config(test_config)
    assert test_config["parameters"]["order"] == ["R", "A", "H", "L", "C", "dc"]
    assert test_config["parameters"]["cst"]["C"]["scale"] == 1.0e-12
    assert test_config["sampling"]["dimension_order"] == [
        "u_R",
        "u_A",
        "u_rho",
        "u_L",
        "u_C",
        "u_dc",
    ]
    assert test_config["sampling"]["seed"] == 42
    assert test_config["sampling"]["candidates_total"] == 16384
    assert test_config["sampling"]["target_valid_total"] == 12000
    assert test_config["frequency"] == {
        "start_mhz": 0.0,
        "stop_mhz": 200.0,
        "points": 2001,
        "step_mhz": 0.1,
        "target_mhz": 63.8,
        "tolerance_mhz": 1.0e-6,
    }


def test_runtime_setting_does_not_change_experiment_hash(test_config: dict) -> None:
    changed = deepcopy(test_config)
    changed["cst"]["child_chunk_size"] = 7
    model_hash = model_sha256(test_config)
    assert experiment_sha256(test_config, model_hash) == experiment_sha256(changed, model_hash)
    assert runtime_config_sha256(test_config) != runtime_config_sha256(changed)


def test_resource_auto_resume_runtime_defaults(test_config: dict) -> None:
    assert test_config["cst"]["child_chunk_size"] == 5
    assert test_config["cst"]["resource_retry_pause_seconds"] == 60
    assert test_config["cst"]["resource_failure_limit"] == 10


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("resource_retry_pause_seconds", -1),
        ("resource_failure_limit", 0),
    ],
)
def test_resource_auto_resume_runtime_settings_are_validated(
    test_config: dict,
    key: str,
    value: int,
) -> None:
    changed = deepcopy(test_config)
    changed["cst"][key] = value
    with pytest.raises(ConfigError, match=key):
        validate_config(changed)


def test_result_tree_contract_cannot_be_silently_changed(test_config: dict) -> None:
    changed = deepcopy(test_config)
    changed["outputs"]["fields"]["h"]["tree_include"] = ["Probes", "H-Field", "other"]
    with pytest.raises(ConfigError, match="tree_include"):
        validate_config(changed)
