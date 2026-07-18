from __future__ import annotations

import copy
import hashlib
import json
import math
from pathlib import Path
from typing import Any

import yaml


EXPECTED_PARAMETER_ORDER = ["R", "A", "H", "L", "C", "dc"]
EXPECTED_A_VALUES = [4, 8, 12, 16]
EXPECTED_SOBOL_SEED = 42
EXPECTED_DIMENSION_ORDER = ["u_R", "u_A", "u_rho", "u_L", "u_C", "u_dc"]
EXPECTED_CANDIDATES_TOTAL = 16384
EXPECTED_MAIN_CANDIDATES = 12000
EXPECTED_TARGET_VALID_TOTAL = 12000
EXPECTED_RANGES = {
    "R_mm": [50.0, 200.0],
    "rho": [1.5, 4.0],
    "H_mm": [80.0, 500.0],
    "L_mm": [20.0, 50.0],
    "C_pf": [5.0, 210.0],
    "dc": [0.30, 0.60],
}
EXPECTED_UNITS = {
    "R": "mm",
    "A": "count",
    "H": "mm",
    "L": "mm",
    "C": "pF",
    "dc": "dimensionless",
}
EXPECTED_CST_SCALES = {
    "R": 1.0,
    "A": 1.0,
    "H": 1.0,
    "L": 1.0,
    "C": 1.0e-12,
    "dc": 1.0,
}
APPROVED_CST_CLEANUP_PROCESS_NAMES = [
    "CST DESIGN ENVIRONMENT_AMD64.exe",
    "Solver_HF_Tet_FD_AMD64.exe",
    "CSTDesignEnvironment.exe",
    "CSTStudio.exe",
    "CSTStudioSuite.exe",
    "CSTSolver.exe",
    "CSTSolverServer.exe",
]


class ConfigError(ValueError):
    """Raised when a configuration would change the approved experiment."""


def default_config_path(project_root: str | Path | None = None) -> Path:
    root = Path(project_root).resolve() if project_root else Path(__file__).resolve().parents[2]
    local = root / "configs" / "dataset.local.yaml"
    return local if local.exists() else root / "configs" / "dataset.yaml"


def load_config(config_path: str | Path | None = None) -> dict[str, Any]:
    """Load the base YAML plus an optional local override and validate it."""
    path = Path(config_path).resolve() if config_path else default_config_path()
    if not path.exists():
        raise FileNotFoundError(f"configuration not found: {path}")

    project_root = _project_root_for_config(path)
    base_path = project_root / "configs" / "dataset.yaml"
    if path != base_path.resolve():
        base = _read_yaml(base_path)
        override = _read_yaml(path)
        config = _deep_merge(base, override)
        source_paths = [base_path.resolve(), path]
    else:
        config = _read_yaml(path)
        source_paths = [path]

    config["_project_root"] = str(project_root)
    config["_config_paths"] = [str(item) for item in source_paths]
    _resolve_paths(config, project_root)
    validate_config(config)
    return config


def validate_config(config: dict[str, Any]) -> None:
    """Reject silent changes to the approved cylinder dataset definition."""
    errors: list[str] = []

    parameter_cfg = config.get("parameters", {})
    if list(parameter_cfg.get("order", [])) != EXPECTED_PARAMETER_ORDER:
        errors.append(
            f"parameters.order must be {EXPECTED_PARAMETER_ORDER}, got {parameter_cfg.get('order')}"
        )
    if dict(parameter_cfg.get("units", {})) != EXPECTED_UNITS:
        errors.append(f"parameters.units must be {EXPECTED_UNITS}")

    cst_parameters = parameter_cfg.get("cst", {})
    for name in EXPECTED_PARAMETER_ORDER:
        spec = cst_parameters.get(name, {})
        if spec.get("name") != name:
            errors.append(f"parameters.cst.{name}.name must be {name!r}")
        try:
            scale = float(spec.get("scale"))
        except (TypeError, ValueError):
            scale = math.nan
        if not math.isclose(scale, EXPECTED_CST_SCALES[name], rel_tol=0.0, abs_tol=1e-18):
            errors.append(
                f"parameters.cst.{name}.scale must be {EXPECTED_CST_SCALES[name]:.17g}, got {spec.get('scale')}"
            )

    sampling = config.get("sampling", {})
    if sampling.get("method") != "scrambled_sobol":
        errors.append("sampling.method must be 'scrambled_sobol'")
    if sampling.get("formula_version") != "cylinder_v2_joint_6d":
        errors.append("sampling.formula_version must be 'cylinder_v2_joint_6d'")
    if list(sampling.get("dimension_order", [])) != EXPECTED_DIMENSION_ORDER:
        errors.append(f"sampling.dimension_order must be {EXPECTED_DIMENSION_ORDER}")
    if [int(value) for value in sampling.get("a_values", [])] != EXPECTED_A_VALUES:
        errors.append(f"sampling.a_values must be {EXPECTED_A_VALUES}")
    _expect_int(sampling, "seed", EXPECTED_SOBOL_SEED, errors)
    _expect_int(sampling, "candidates_total", EXPECTED_CANDIDATES_TOTAL, errors)
    _expect_int(sampling, "main_candidates", EXPECTED_MAIN_CANDIDATES, errors)
    _expect_int(sampling, "target_valid_total", EXPECTED_TARGET_VALID_TOTAL, errors)
    legacy_sampling_keys = {
        "seeds",
        "candidates_per_group",
        "main_per_group",
        "target_valid_per_group",
    }
    unexpected_legacy_keys = sorted(legacy_sampling_keys.intersection(sampling))
    if unexpected_legacy_keys:
        errors.append(
            "sampling contains incompatible v1 keys: " + ", ".join(unexpected_legacy_keys)
        )
    actual_ranges = sampling.get("ranges", {})
    for name, expected_range in EXPECTED_RANGES.items():
        try:
            actual_range = [float(value) for value in actual_ranges.get(name, [])]
        except (TypeError, ValueError):
            actual_range = []
        if actual_range != expected_range:
            errors.append(
                f"sampling.ranges.{name} must be {expected_range}, got {actual_ranges.get(name)}"
            )

    frequency = config.get("frequency", {})
    expected_frequency = {
        "start_mhz": 0.0,
        "stop_mhz": 200.0,
        "points": 2001,
        "step_mhz": 0.1,
        "target_mhz": 63.8,
    }
    for key, expected_value in expected_frequency.items():
        actual_frequency = frequency.get(key)
        if isinstance(expected_value, int):
            matches = (
                int(actual_frequency) == expected_value
                if actual_frequency is not None
                else False
            )
        else:
            try:
                matches = math.isclose(
                    float(actual_frequency),
                    expected_value,
                    rel_tol=0.0,
                    abs_tol=1e-12,
                )
            except (TypeError, ValueError):
                matches = False
        if not matches:
            errors.append(
                f"frequency.{key} must be {expected_value}, got {actual_frequency}"
            )
    try:
        tolerance = float(frequency.get("tolerance_mhz"))
        if not math.isclose(tolerance, 1.0e-6, rel_tol=0.0, abs_tol=1.0e-15):
            errors.append("frequency.tolerance_mhz must be 1e-6")
    except (TypeError, ValueError):
        errors.append("frequency.tolerance_mhz must be numeric")

    if not _target_is_on_grid(frequency):
        errors.append("frequency.target_mhz must lie exactly on the configured grid")

    outputs = config.get("outputs", {})
    if outputs.get("flatten_order") != "field_probe_frequency":
        errors.append("outputs.flatten_order must be 'field_probe_frequency'")
    if outputs.get("result_component") != "Abs":
        errors.append("outputs.result_component must be 'Abs'")
    expected_field_outputs = {
        "h": (["Probes", "H-Field"], "fields/H/H_{index03}.txt"),
        "e": (["Probes", "E-Field"], "fields/E/E_{index03}.txt"),
    }
    for field_name in ("h", "e"):
        field_cfg = outputs.get("fields", {}).get(field_name, {})
        if int(field_cfg.get("expected_probes", -1)) != 31:
            errors.append(f"outputs.fields.{field_name}.expected_probes must be 31")
        expected_include, expected_template = expected_field_outputs[field_name]
        if list(field_cfg.get("tree_include", [])) != expected_include:
            errors.append(
                f"outputs.fields.{field_name}.tree_include must be {expected_include}"
            )
        if str(field_cfg.get("output_template", "")) != expected_template:
            errors.append(
                f"outputs.fields.{field_name}.output_template must be {expected_template!r}"
            )

    cst = config.get("cst", {})
    if bool(cst.get("connect_to_existing_environment", True)):
        errors.append("cst.connect_to_existing_environment must be false")
    if bool(cst.get("save_project", True)):
        errors.append("cst.save_project must be false")
    if cst.get("export_method") != "results_api":
        errors.append("cst.export_method must be 'results_api'")
    if cst.get("frequency_unit") != "MHz":
        errors.append("cst.frequency_unit must be 'MHz'")
    if not bool(cst.get("set_frequency_before_solve", False)):
        errors.append("cst.set_frequency_before_solve must be true")
    if int(cst.get("attempts_per_child", 0)) < 1:
        errors.append("cst.attempts_per_child must be at least 1")
    if int(cst.get("max_candidate_attempts", 0)) < int(cst.get("attempts_per_child", 1)):
        errors.append("cst.max_candidate_attempts must be >= cst.attempts_per_child")
    try:
        resource_retry_pause_seconds = float(cst.get("resource_retry_pause_seconds"))
    except (TypeError, ValueError):
        resource_retry_pause_seconds = -1
    if resource_retry_pause_seconds < 0:
        errors.append("cst.resource_retry_pause_seconds must be at least 0")
    try:
        resource_failure_limit = int(cst.get("resource_failure_limit"))
    except (TypeError, ValueError):
        resource_failure_limit = 0
    if resource_failure_limit < 1:
        errors.append("cst.resource_failure_limit must be at least 1")
    try:
        scan_log_every = int(cst.get("supervisor_scan_log_every", 0))
    except (TypeError, ValueError):
        scan_log_every = 0
    if scan_log_every < 1:
        errors.append("cst.supervisor_scan_log_every must be at least 1")
    cleanup_names = list(cst.get("supervisor_cleanup_process_names", []))
    if cleanup_names != APPROVED_CST_CLEANUP_PROCESS_NAMES:
        errors.append(
            "cst.supervisor_cleanup_process_names must match the approved "
            "user-level CST process allowlist"
        )

    dataset = config.get("dataset", {})
    if not dataset.get("root_dir"):
        errors.append("dataset.root_dir is required")
    if not bool(dataset.get("strict", False)):
        errors.append("dataset.strict must be true")
    if not cst.get("template_path"):
        errors.append("cst.template_path is required")

    if errors:
        raise ConfigError("invalid cylinder dataset configuration:\n- " + "\n- ".join(errors))


def dataset_paths(config: dict[str, Any]) -> dict[str, Path]:
    root = Path(config["dataset"]["root_dir"])
    return {
        "root": root,
        "plans": root / "plans",
        "plan": root / "plans" / "candidate_plan.csv",
        "plan_metadata": root / "plans" / "plan_metadata.json",
        "result_tree_schema": root / "plans" / "result_tree_schema.json",
        "raw": root / "raw",
        "staging": root / ".staging",
        "logs": root / "logs",
        "diagnostics": root / "logs" / "diagnostics",
        "simulation_log": root / "logs" / "simulation_log.csv",
        "supervisor_log": root / "logs" / "supervisor_log.txt",
        "run_lock": root / "logs" / "simulate.lock",
    }


def model_sha256(config: dict[str, Any]) -> str:
    return file_sha256(Path(config["cst"]["template_path"]))


def experiment_definition(config: dict[str, Any], model_hash: str | None = None) -> dict[str, Any]:
    model_hash = model_hash or model_sha256(config)
    return {
        "schema": "cylinder_experiment_v2",
        "model_sha256": model_hash,
        "parameters": copy.deepcopy(config["parameters"]),
        "sampling": copy.deepcopy(config["sampling"]),
        "frequency": copy.deepcopy(config["frequency"]),
        "outputs": copy.deepcopy(config["outputs"]),
        "cst_scientific": {
            "frequency_unit": config["cst"].get("frequency_unit"),
            "set_frequency_before_solve": bool(config["cst"].get("set_frequency_before_solve")),
            "export_method": config["cst"].get("export_method"),
        },
    }


def experiment_sha256(config: dict[str, Any], model_hash: str | None = None) -> str:
    return canonical_json_sha256(experiment_definition(config, model_hash=model_hash))


def runtime_config_sha256(config: dict[str, Any]) -> str:
    payload = {key: value for key, value in config.items() if not str(key).startswith("_")}
    return canonical_json_sha256(payload)


def canonical_json_sha256(payload: Any) -> str:
    data = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _project_root_for_config(path: Path) -> Path:
    if path.parent.name.lower() == "configs":
        return path.parent.parent.resolve()
    return Path(__file__).resolve().parents[2]


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"configuration not found: {path}")
    with path.open("r", encoding="utf-8") as handle:
        payload = yaml.safe_load(handle) or {}
    if not isinstance(payload, dict):
        raise ConfigError(f"configuration root must be a mapping: {path}")
    return payload


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def _resolve_paths(config: dict[str, Any], project_root: Path) -> None:
    dataset_root = Path(str(config["dataset"]["root_dir"]))
    if not dataset_root.is_absolute():
        dataset_root = project_root / dataset_root
    config["dataset"]["root_dir"] = str(dataset_root.resolve())

    for key in ("template_path", "runtime_dir"):
        value = config.get("cst", {}).get(key)
        if not value:
            continue
        path = Path(str(value))
        if not path.is_absolute():
            path = project_root / path
        config["cst"][key] = str(path.resolve())

    api_path = config.get("cst", {}).get("python_api_path")
    if api_path:
        path = Path(str(api_path))
        if not path.is_absolute():
            path = project_root / path
        config["cst"]["python_api_path"] = str(path.resolve())


def _expect_int(mapping: dict[str, Any], key: str, expected: int, errors: list[str]) -> None:
    raw_value = mapping.get(key)
    try:
        actual = int(raw_value) if raw_value is not None else None
    except (TypeError, ValueError):
        actual = None
    if actual != expected:
        errors.append(f"sampling.{key} must be {expected}, got {mapping.get(key)}")


def _target_is_on_grid(frequency: dict[str, Any]) -> bool:
    try:
        start = float(frequency["start_mhz"])
        step = float(frequency["step_mhz"])
        target = float(frequency["target_mhz"])
        points = int(frequency["points"])
    except (KeyError, TypeError, ValueError):
        return False
    index = round((target - start) / step)
    return 0 <= index < points and math.isclose(
        start + index * step,
        target,
        rel_tol=0.0,
        abs_tol=1e-12,
    )
