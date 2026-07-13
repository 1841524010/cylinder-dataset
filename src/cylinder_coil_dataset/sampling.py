from __future__ import annotations

import hashlib
import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import scipy
from scipy.stats import qmc

from .config import (
    dataset_paths,
    experiment_sha256,
    file_sha256,
    model_sha256,
)


PLAN_COLUMNS = [
    "candidate_id",
    "A",
    "sobol_seed",
    "sobol_index",
    "candidate_role",
    "u_R",
    "u_rho",
    "u_L",
    "u_C",
    "u_dc",
    "R",
    "rho",
    "H",
    "L",
    "C",
    "dc",
]
PLAN_SCHEMA_VERSION = "cylinder_candidate_plan_v1"


class PlanError(ValueError):
    """Raised when a candidate plan is missing or inconsistent."""


def generate_candidate_plan(
    config: dict[str, Any],
    output_path: str | Path | None = None,
    force: bool = False,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Generate and atomically save the approved 4x4096 candidate plan."""
    paths = dataset_paths(config)
    plan_path = Path(output_path) if output_path else paths["plan"]
    metadata_path = plan_path.with_name("plan_metadata.json")
    if plan_path.exists() and not force:
        raise FileExistsError(
            f"candidate plan already exists: {plan_path}; use --force-plan only after reviewing the impact"
        )
    if force and plan_path.resolve() == paths["plan"].resolve():
        raw_has_samples = paths["raw"].is_dir() and any(paths["raw"].iterdir())
        protected_state = [
            path
            for path in (
                paths["result_tree_schema"],
                paths["simulation_log"],
            )
            if path.exists()
        ]
        if raw_has_samples or protected_state:
            raise PlanError(
                "refusing to replace the candidate plan after raw data or run state exists"
            )

    sampling = config["sampling"]
    groups: list[pd.DataFrame] = []
    for a_value in [int(value) for value in sampling["a_values"]]:
        seed = int(sampling["seeds"][str(a_value)])
        sampler = qmc.Sobol(d=5, scramble=True, seed=seed)
        unit = sampler.random_base2(m=12)
        if unit.shape != (4096, 5):
            raise PlanError(f"unexpected Sobol shape for A={a_value}: {unit.shape}")
        groups.append(_transform_group(unit, a_value=a_value, seed=seed, config=config))

    plan = pd.concat(groups, ignore_index=True)[PLAN_COLUMNS]
    validate_candidate_plan(plan, config)

    payload = canonical_plan_bytes(plan)
    plan_hash = hashlib.sha256(payload).hexdigest()
    current_model_hash = model_sha256(config)
    metadata = {
        "schema_version": PLAN_SCHEMA_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "plan_path": str(plan_path.resolve()),
        "plan_sha256": plan_hash,
        "model_sha256": current_model_hash,
        "experiment_sha256": experiment_sha256(config, model_hash=current_model_hash),
        "formula_version": sampling["formula_version"],
        "parameter_order": list(config["parameters"]["order"]),
        "sobol_dimension_order": list(sampling["dimension_order"]),
        "a_values": [int(value) for value in sampling["a_values"]],
        "seeds": {str(key): int(value) for key, value in sampling["seeds"].items()},
        "candidates_per_group": int(sampling["candidates_per_group"]),
        "main_per_group": int(sampling["main_per_group"]),
        "target_valid_per_group": int(sampling["target_valid_per_group"]),
        "scipy_version": scipy.__version__,
    }

    plan_path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_bytes(plan_path, payload)
    _atomic_write_text(
        metadata_path,
        json.dumps(metadata, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    )
    return plan, metadata


def load_candidate_plan(config: dict[str, Any], plan_path: str | Path | None = None) -> pd.DataFrame:
    path = Path(plan_path) if plan_path else dataset_paths(config)["plan"]
    if not path.exists():
        raise FileNotFoundError(f"candidate plan not found: {path}")
    plan = pd.read_csv(path, encoding="utf-8")
    validate_candidate_plan(plan, config)
    return plan


def load_plan_metadata(config: dict[str, Any], metadata_path: str | Path | None = None) -> dict[str, Any]:
    path = Path(metadata_path) if metadata_path else dataset_paths(config)["plan_metadata"]
    if not path.exists():
        raise FileNotFoundError(f"plan metadata not found: {path}")
    with path.open("r", encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise PlanError(f"plan metadata must be an object: {path}")
    return payload


def validate_plan_files(config: dict[str, Any]) -> tuple[pd.DataFrame, dict[str, Any]]:
    paths = dataset_paths(config)
    plan = load_candidate_plan(config, paths["plan"])
    metadata = load_plan_metadata(config, paths["plan_metadata"])
    actual_plan_hash = file_sha256(paths["plan"])
    if metadata.get("plan_sha256") != actual_plan_hash:
        raise PlanError(
            f"candidate plan hash mismatch: metadata={metadata.get('plan_sha256')} actual={actual_plan_hash}"
        )
    current_model_hash = model_sha256(config)
    if metadata.get("model_sha256") != current_model_hash:
        raise PlanError("CST template hash differs from the model frozen by plan_metadata.json")
    current_experiment_hash = experiment_sha256(config, model_hash=current_model_hash)
    if metadata.get("experiment_sha256") != current_experiment_hash:
        raise PlanError("experiment definition differs from plan_metadata.json")
    return plan, metadata


def validate_candidate_plan(plan: pd.DataFrame, config: dict[str, Any]) -> None:
    errors: list[str] = []
    if list(plan.columns) != PLAN_COLUMNS:
        errors.append(f"plan columns must be {PLAN_COLUMNS}, got {list(plan.columns)}")
        if errors:
            raise PlanError("invalid candidate plan:\n- " + "\n- ".join(errors))

    sampling = config["sampling"]
    expected_groups = [int(value) for value in sampling["a_values"]]
    expected_per_group = int(sampling["candidates_per_group"])
    expected_total = len(expected_groups) * expected_per_group
    if len(plan) != expected_total:
        errors.append(f"plan rows must be {expected_total}, got {len(plan)}")
    if plan["candidate_id"].astype(str).duplicated().any():
        errors.append("candidate_id values must be unique")

    for a_value in expected_groups:
        group = plan[plan["A"].astype(int) == a_value].copy()
        group = group.sort_values("sobol_index")
        if len(group) != expected_per_group:
            errors.append(f"A={a_value} must contain {expected_per_group} rows, got {len(group)}")
            continue
        expected_indices = np.arange(expected_per_group, dtype=np.int64)
        actual_indices = group["sobol_index"].to_numpy(dtype=np.int64)
        if not np.array_equal(actual_indices, expected_indices):
            errors.append(f"A={a_value} sobol_index must be 0..{expected_per_group - 1}")
        seed = int(sampling["seeds"][str(a_value)])
        if not np.all(group["sobol_seed"].to_numpy(dtype=np.int64) == seed):
            errors.append(f"A={a_value} sobol_seed must be {seed}")
        expected_ids = np.asarray(
            [f"A{a_value:02d}_sobol_{index:04d}" for index in expected_indices],
            dtype=object,
        )
        if not np.array_equal(group["candidate_id"].astype(str).to_numpy(), expected_ids):
            errors.append(f"A={a_value} candidate_id values are inconsistent")
        main_count = int((group["candidate_role"].astype(str) == "main").sum())
        reserve_count = int((group["candidate_role"].astype(str) == "reserve").sum())
        if main_count != int(sampling["main_per_group"]):
            errors.append(f"A={a_value} main rows must be {sampling['main_per_group']}, got {main_count}")
        if reserve_count != expected_per_group - int(sampling["main_per_group"]):
            errors.append(f"A={a_value} reserve row count is incorrect")

    unit_columns = list(sampling["dimension_order"])
    unit = plan[unit_columns].to_numpy(dtype=np.float64)
    if not np.isfinite(unit).all() or np.any(unit < 0.0) or np.any(unit >= 1.0):
        errors.append("Sobol unit coordinates must be finite and in [0, 1)")

    recalculated = _recalculate_parameters(plan, config)
    for name in ("R", "rho", "H", "L", "C", "dc"):
        actual = plan[name].to_numpy(dtype=np.float64)
        expected = recalculated[name]
        if not np.allclose(actual, expected, rtol=1e-12, atol=1e-12):
            errors.append(f"column {name} does not match the approved sampling formula")

    ranges = sampling["ranges"]
    checks = {
        "R": ranges["R_mm"],
        "rho": ranges["rho"],
        "H": ranges["H_mm"],
        "L": ranges["L_mm"],
        "C": ranges["C_pf"],
        "dc": ranges["dc"],
    }
    for name, (low, high) in checks.items():
        values = plan[name].to_numpy(dtype=np.float64)
        if np.any(values < float(low) - 1e-10) or np.any(values > float(high) + 1e-10):
            errors.append(f"column {name} is outside [{low}, {high}]")

    if errors:
        raise PlanError("invalid candidate plan:\n- " + "\n- ".join(errors))


def canonical_plan_bytes(plan: pd.DataFrame) -> bytes:
    text = plan[PLAN_COLUMNS].to_csv(
        None,
        index=False,
        lineterminator="\n",
        float_format="%.17g",
    )
    return text.encode("utf-8")


def candidate_parameters(row: pd.Series | dict[str, Any]) -> dict[str, float]:
    return {name: float(row[name]) for name in ("R", "A", "H", "L", "C", "dc")}


def _transform_group(
    unit: np.ndarray,
    a_value: int,
    seed: int,
    config: dict[str, Any],
) -> pd.DataFrame:
    count = unit.shape[0]
    frame = pd.DataFrame(unit, columns=config["sampling"]["dimension_order"])
    main_count = int(config["sampling"]["main_per_group"])
    frame.insert(
        0,
        "candidate_role",
        np.where(np.arange(count) < main_count, "main", "reserve"),
    )
    frame.insert(0, "sobol_index", np.arange(count, dtype=np.int64))
    frame.insert(0, "sobol_seed", seed)
    frame.insert(0, "A", a_value)
    frame.insert(0, "candidate_id", [f"A{a_value:02d}_sobol_{index:04d}" for index in range(count)])

    params = _recalculate_parameters(frame, config)
    for name in ("R", "rho", "H", "L", "C", "dc"):
        frame[name] = params[name]
    return frame


def _recalculate_parameters(plan: pd.DataFrame, config: dict[str, Any]) -> dict[str, np.ndarray]:
    ranges = config["sampling"]["ranges"]
    u_r = plan["u_R"].to_numpy(dtype=np.float64)
    u_rho = plan["u_rho"].to_numpy(dtype=np.float64)
    u_l = plan["u_L"].to_numpy(dtype=np.float64)
    u_c = plan["u_C"].to_numpy(dtype=np.float64)
    u_dc = plan["u_dc"].to_numpy(dtype=np.float64)

    r_low, r_high = [float(value) for value in ranges["R_mm"]]
    r_value = r_low + u_r * (r_high - r_low)

    rho_low, rho_high = [float(value) for value in ranges["rho"]]
    h_low, h_high = [float(value) for value in ranges["H_mm"]]
    conditional_low = np.maximum(rho_low, h_low / r_value)
    conditional_high = np.minimum(rho_high, h_high / r_value)
    if np.any(conditional_low > conditional_high):
        raise PlanError("conditional rho bounds are empty for at least one R value")
    rho_value = conditional_low + u_rho * (conditional_high - conditional_low)
    h_value = r_value * rho_value

    l_low, l_high = [float(value) for value in ranges["L_mm"]]
    l_value = l_low + u_l * (l_high - l_low)

    c_low, c_high = [float(value) for value in ranges["C_pf"]]
    log_c = math.log10(c_low) + u_c * (math.log10(c_high) - math.log10(c_low))
    c_value = np.power(10.0, log_c)

    dc_low, dc_high = [float(value) for value in ranges["dc"]]
    dc_value = dc_low + u_dc * (dc_high - dc_low)
    return {
        "R": r_value,
        "rho": rho_value,
        "H": h_value,
        "L": l_value,
        "C": c_value,
        "dc": dc_value,
    }


def _atomic_write_bytes(path: Path, payload: bytes) -> None:
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temp.write_bytes(payload)
    os.replace(temp, path)


def _atomic_write_text(path: Path, text: str) -> None:
    _atomic_write_bytes(path, text.encode("utf-8"))
