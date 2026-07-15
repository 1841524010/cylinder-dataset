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
    "u_A",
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
PLAN_SCHEMA_VERSION = "cylinder_candidate_plan_v2"


class PlanError(ValueError):
    """Raised when a candidate plan is missing or inconsistent."""


def generate_candidate_plan(
    config: dict[str, Any],
    output_path: str | Path | None = None,
    force: bool = False,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Generate and atomically save the frozen joint six-dimensional plan."""
    paths = dataset_paths(config)
    plan_path = Path(output_path) if output_path else paths["plan"]
    metadata_path = plan_path.with_name("plan_metadata.json")
    if plan_path.exists() and not force:
        raise FileExistsError(
            f"candidate plan already exists: {plan_path}; use --force-plan only after reviewing the impact"
        )
    if force and plan_path.resolve() == paths["plan"].resolve():
        raw_has_samples = paths["raw"].is_dir() and any(paths["raw"].iterdir())
        staging_has_items = paths["staging"].is_dir() and any(paths["staging"].iterdir())
        protected_state = [
            path
            for path in (
                paths["result_tree_schema"],
                paths["simulation_log"],
            )
            if path.exists()
        ]
        if raw_has_samples or staging_has_items or protected_state:
            raise PlanError(
                "refusing to replace the candidate plan after raw data, staging data, or run state exists"
            )

    sampling = config["sampling"]
    dimension_order = list(sampling["dimension_order"])
    count = int(sampling["candidates_total"])
    exponent = int(round(math.log2(count)))
    if 2**exponent != count:
        raise PlanError("sampling.candidates_total must be an exact power of two")

    seed = int(sampling["seed"])
    sampler = qmc.Sobol(d=len(dimension_order), scramble=True, seed=seed)
    unit = sampler.random_base2(m=exponent)
    if unit.shape != (count, len(dimension_order)):
        raise PlanError(
            f"unexpected Sobol shape: expected {(count, len(dimension_order))}, got {unit.shape}"
        )
    plan = _transform_plan(unit, seed=seed, config=config)[PLAN_COLUMNS]
    validate_candidate_plan(plan, config)

    payload = canonical_plan_bytes(plan)
    plan_hash = hashlib.sha256(payload).hexdigest()
    current_model_hash = model_sha256(config)
    main_count = int(sampling["main_candidates"])
    metadata = {
        "schema_version": PLAN_SCHEMA_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "plan_path": str(plan_path.resolve()),
        "plan_sha256": plan_hash,
        "model_sha256": current_model_hash,
        "experiment_sha256": experiment_sha256(config, model_hash=current_model_hash),
        "formula_version": sampling["formula_version"],
        "parameter_order": list(config["parameters"]["order"]),
        "sobol_dimension_order": dimension_order,
        "sobol_seed": seed,
        "a_values": [int(value) for value in sampling["a_values"]],
        "candidates_total": count,
        "main_candidates": main_count,
        "reserve_candidates": count - main_count,
        "target_valid_total": int(sampling["target_valid_total"]),
        "candidate_id_format": "sample_{one_based_index:06d}",
        "scipy_version": scipy.__version__,
    }

    plan_path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_bytes(plan_path, payload)
    _atomic_write_text(
        metadata_path,
        json.dumps(metadata, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    )
    return plan, metadata


def load_candidate_plan(
    config: dict[str, Any],
    plan_path: str | Path | None = None,
) -> pd.DataFrame:
    path = Path(plan_path) if plan_path else dataset_paths(config)["plan"]
    if not path.exists():
        raise FileNotFoundError(f"candidate plan not found: {path}")
    plan = pd.read_csv(path, encoding="utf-8", float_precision="round_trip")
    validate_candidate_plan(plan, config)
    return plan


def load_plan_metadata(
    config: dict[str, Any],
    metadata_path: str | Path | None = None,
) -> dict[str, Any]:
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
    metadata = load_plan_metadata(config, paths["plan_metadata"])
    _validate_metadata_contract(metadata, config)
    plan = load_candidate_plan(config, paths["plan"])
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
    if list(plan.columns) != PLAN_COLUMNS:
        raise PlanError(
            "invalid candidate plan:\n- "
            f"plan columns must be {PLAN_COLUMNS}, got {list(plan.columns)}"
        )

    errors: list[str] = []
    sampling = config["sampling"]
    expected_total = int(sampling["candidates_total"])
    main_count = int(sampling["main_candidates"])
    seed = int(sampling["seed"])
    if len(plan) != expected_total:
        errors.append(f"plan rows must be {expected_total}, got {len(plan)}")
    if plan["candidate_id"].astype(str).duplicated().any():
        errors.append("candidate_id values must be unique")

    expected_indices = np.arange(expected_total, dtype=np.int64)
    actual_indices = plan["sobol_index"].to_numpy(dtype=np.int64)
    if not np.array_equal(actual_indices, expected_indices):
        errors.append(f"sobol_index must be 0..{expected_total - 1} in global order")
    expected_ids = np.asarray(
        [f"sample_{index + 1:06d}" for index in expected_indices],
        dtype=object,
    )
    if not np.array_equal(plan["candidate_id"].astype(str).to_numpy(), expected_ids):
        errors.append("candidate_id must be sample_000001..sample_016384 in global order")
    if not np.all(plan["sobol_seed"].to_numpy(dtype=np.int64) == seed):
        errors.append(f"sobol_seed must be {seed} for every candidate")

    expected_roles = np.where(expected_indices < main_count, "main", "reserve")
    if not np.array_equal(plan["candidate_role"].astype(str).to_numpy(), expected_roles):
        errors.append("candidate_role does not match the frozen main/reserve boundary")

    unit_columns = list(sampling["dimension_order"])
    unit = plan[unit_columns].to_numpy(dtype=np.float64)
    if not np.isfinite(unit).all() or np.any(unit < 0.0) or np.any(unit >= 1.0):
        errors.append("Sobol unit coordinates must be finite and in [0, 1)")
    else:
        exponent = int(round(math.log2(expected_total)))
        expected_unit = qmc.Sobol(
            d=len(unit_columns),
            scramble=True,
            seed=seed,
        ).random_base2(m=exponent)
        if not np.array_equal(unit, expected_unit):
            errors.append("Sobol unit coordinates differ from the frozen seed/index sequence")

        a_values = np.asarray([int(value) for value in sampling["a_values"]], dtype=np.int64)
        expected_a = a_values[np.floor(unit[:, unit_columns.index("u_A")] * len(a_values)).astype(int)]
        actual_a = plan["A"].to_numpy(dtype=np.int64)
        if not np.array_equal(actual_a, expected_a):
            errors.append("A does not match the four equal-width u_A intervals")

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


def _transform_plan(
    unit: np.ndarray,
    seed: int,
    config: dict[str, Any],
) -> pd.DataFrame:
    count = unit.shape[0]
    sampling = config["sampling"]
    frame = pd.DataFrame(unit, columns=sampling["dimension_order"])
    indices = np.arange(count, dtype=np.int64)
    main_count = int(sampling["main_candidates"])
    a_values = np.asarray([int(value) for value in sampling["a_values"]], dtype=np.int64)
    a_indices = np.floor(frame["u_A"].to_numpy(dtype=np.float64) * len(a_values)).astype(int)

    frame.insert(0, "candidate_role", np.where(indices < main_count, "main", "reserve"))
    frame.insert(0, "sobol_index", indices)
    frame.insert(0, "sobol_seed", seed)
    frame.insert(0, "A", a_values[a_indices])
    frame.insert(0, "candidate_id", [f"sample_{index + 1:06d}" for index in indices])

    params = _recalculate_parameters(frame, config)
    for name in ("R", "rho", "H", "L", "C", "dc"):
        frame[name] = params[name]
    return frame


def _recalculate_parameters(
    plan: pd.DataFrame,
    config: dict[str, Any],
) -> dict[str, np.ndarray]:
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


def _validate_metadata_contract(metadata: dict[str, Any], config: dict[str, Any]) -> None:
    schema = str(metadata.get("schema_version", ""))
    if schema != PLAN_SCHEMA_VERSION:
        raise PlanError(
            f"incompatible candidate plan schema {schema or '<missing>'}; "
            f"expected {PLAN_SCHEMA_VERSION}. Existing research artifacts were not modified"
        )
    sampling = config["sampling"]
    expected = {
        "formula_version": sampling["formula_version"],
        "parameter_order": list(config["parameters"]["order"]),
        "sobol_dimension_order": list(sampling["dimension_order"]),
        "sobol_seed": int(sampling["seed"]),
        "a_values": [int(value) for value in sampling["a_values"]],
        "candidates_total": int(sampling["candidates_total"]),
        "main_candidates": int(sampling["main_candidates"]),
        "reserve_candidates": int(sampling["candidates_total"])
        - int(sampling["main_candidates"]),
        "target_valid_total": int(sampling["target_valid_total"]),
    }
    for key, value in expected.items():
        if metadata.get(key) != value:
            raise PlanError(
                f"plan metadata {key}={metadata.get(key)!r} differs from expected {value!r}"
            )


def _atomic_write_bytes(path: Path, payload: bytes) -> None:
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temp.write_bytes(payload)
    os.replace(temp, path)


def _atomic_write_text(path: Path, text: str) -> None:
    _atomic_write_bytes(path, text.encode("utf-8"))
