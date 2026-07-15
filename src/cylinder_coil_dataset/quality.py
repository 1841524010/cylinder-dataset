from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Iterable

import numpy as np

from .config import dataset_paths
from .parsing import expected_probe_paths, load_sample_output


FORBIDDEN_COMPONENT_RE = re.compile(
    r"\(\s*(?:x|y|z|re|im)\s*\)|\b(?:real|imag|imaginary)\b",
    re.IGNORECASE,
)


class QualityError(ValueError):
    """Raised when a sample or CST result tree fails a hard QA rule."""


def expected_output_dim(config: dict[str, Any]) -> int:
    points = int(config["frequency"]["points"])
    probes = sum(
        int(config["outputs"]["fields"][name]["expected_probes"])
        for name in ("h", "e")
    )
    return probes * points


def tree_item_has_component(tree_path: str, component: str) -> bool:
    pattern = re.compile(
        rf"\(\s*{re.escape(component)}\s*\)(?=$|\s|\[|\\|/)",
        re.IGNORECASE,
    )
    return bool(pattern.search(tree_path))


def tree_item_has_forbidden_component(tree_path: str) -> bool:
    return bool(FORBIDDEN_COMPONENT_RE.search(tree_path))


def select_result_tree_items(
    tree_items: Iterable[str],
    field_name: str,
    config: dict[str, Any],
) -> list[str]:
    field_key = field_name.lower()
    if field_key not in ("h", "e"):
        raise ValueError(f"unknown field name: {field_name}")
    field_cfg = config["outputs"]["fields"][field_key]
    include = [str(term).lower() for term in field_cfg["tree_include"]]
    component = str(config["outputs"]["result_component"])
    expected_count = int(field_cfg["expected_probes"])

    selected = []
    for item in tree_items:
        text = str(item)
        lower = text.lower()
        if not all(term in lower for term in include):
            continue
        if not tree_item_has_component(text, component):
            continue
        if tree_item_has_forbidden_component(text):
            continue
        selected.append(text)

    selected = sorted(set(selected), key=_natural_sort_key)
    if len(selected) != expected_count:
        raise QualityError(
            f"found {len(selected)} {field_key.upper()} {component} probe items; "
            f"expected exactly {expected_count}"
        )
    return selected


def validate_selected_tree_items(
    selected: dict[str, list[str]],
    config: dict[str, Any],
) -> None:
    component = str(config["outputs"]["result_component"])
    for field_name in ("h", "e"):
        items = list(selected.get(field_name, []))
        expected = int(config["outputs"]["fields"][field_name]["expected_probes"])
        if len(items) != expected:
            raise QualityError(
                f"selected {field_name.upper()} tree item count must be {expected}, got {len(items)}"
            )
        for item in items:
            if not tree_item_has_component(item, component):
                raise QualityError(f"selected tree item is not {component}: {item}")
            if tree_item_has_forbidden_component(item):
                raise QualityError(f"selected tree item has a forbidden component: {item}")


def selected_tree_items_from_dir(sample_dir: str | Path) -> dict[str, list[str]]:
    root = Path(sample_dir)
    result: dict[str, list[str]] = {}
    for field_name in ("h", "e"):
        path = root / f"selected_{field_name}_tree_items.txt"
        if not path.exists():
            raise FileNotFoundError(f"selected result-tree file missing: {path}")
        result[field_name] = [
            line.strip()
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines()
            if line.strip()
        ]
    return result


def strict_validate_sample(
    sample_dir: str | Path,
    config: dict[str, Any],
    plan_row: dict[str, Any] | None = None,
    require_metadata: bool = False,
    expected_model_sha256: str | None = None,
    expected_experiment_sha256: str | None = None,
) -> dict[str, Any]:
    root = Path(sample_dir)
    output, summary = load_sample_output(root, config, strict=True)
    if output.size != expected_output_dim(config):
        raise QualityError(
            f"output_dim must be {expected_output_dim(config)}, got {output.size}"
        )
    if not np.isfinite(output).all():
        if np.isnan(output).any():
            raise QualityError("output contains NaN")
        raise QualityError("output contains Inf")

    for field_name in ("h", "e"):
        field_summary = summary["fields"][field_name]
        if float(field_summary["std"]) == 0.0:
            raise QualityError(f"{field_name.upper()} output standard deviation is zero")
        field_size = (
            int(config["outputs"]["fields"][field_name]["expected_probes"])
            * int(config["frequency"]["points"])
        )
        offset = 0 if field_name == "h" else field_size
        block = output[offset : offset + field_size]
        if not np.any(block):
            raise QualityError(f"{field_name.upper()} output is all zero")

    selected = selected_tree_items_from_dir(root)
    validate_selected_tree_items(selected, config)

    metadata: dict[str, Any] | None = None
    metadata_path = root / "metadata.json"
    if require_metadata:
        metadata = read_metadata(root)
        if metadata.get("schema_version") != "cylinder_sample_v2":
            raise QualityError("metadata.schema_version must be 'cylinder_sample_v2'")
        if metadata.get("status") != "valid":
            raise QualityError("metadata.status must be 'valid'")
        _validate_metadata_identity(
            metadata,
            plan_row,
            expected_model_sha256,
            expected_experiment_sha256,
        )
    elif metadata_path.exists():
        metadata = read_metadata(root)

    file_manifest: list[dict[str, Any]] = []
    for field_name in ("h", "e"):
        for path in expected_probe_paths(root, config, field_name):
            file_manifest.append(
                {
                    "path": path.relative_to(root).as_posix(),
                    "size_bytes": int(path.stat().st_size),
                    "rows": int(config["frequency"]["points"]),
                }
            )

    return {
        "strict_passed": True,
        "output_dim": int(output.size),
        "output_shape": {
            "h": [31, int(config["frequency"]["points"])],
            "e": [31, int(config["frequency"]["points"])],
        },
        "fields": summary["fields"],
        "selected_tree_items": selected,
        "files": file_manifest,
        "metadata_present": metadata is not None,
    }


def fast_sample_complete(
    sample_dir: str | Path,
    config: dict[str, Any],
    plan_row: dict[str, Any] | None,
    expected_model_sha256: str,
    expected_experiment_sha256: str,
    expected_schema: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    root = Path(sample_dir)
    if not root.is_dir():
        return False, "sample directory missing"
    try:
        metadata = read_metadata(root)
        if metadata.get("schema_version") != "cylinder_sample_v2":
            return False, "metadata.schema_version is not cylinder_sample_v2"
        if metadata.get("status") != "valid":
            return False, "metadata.status is not valid"
        _validate_metadata_identity(
            metadata,
            plan_row,
            expected_model_sha256,
            expected_experiment_sha256,
        )
        qa = metadata.get("qa", {})
        if not bool(qa.get("strict_passed")):
            return False, "metadata lacks a strict QA pass"
        files = qa.get("files", [])
        expected_count = 62
        if not isinstance(files, list) or len(files) != expected_count:
            return False, f"metadata file manifest must contain {expected_count} entries"
        for item in files:
            relative = str(item.get("path", ""))
            path = root / relative
            expected_size = int(item.get("size_bytes", 0))
            if not path.is_file() or path.stat().st_size <= 0:
                return False, f"output missing or empty: {relative}"
            if expected_size > 0 and path.stat().st_size != expected_size:
                return False, f"output size changed: {relative}"
        selected = metadata.get("export", {}).get("selected_tree_items", {})
        validate_selected_tree_items(selected, config)
        if expected_schema is not None:
            if selected != expected_schema.get("selected_tree_items"):
                return False, "result-tree schema differs from frozen schema"
    except (OSError, ValueError, TypeError, KeyError, QualityError) as exc:
        return False, str(exc)
    return True, "complete"


def freeze_or_validate_result_tree_schema(
    config: dict[str, Any],
    selected: dict[str, list[str]],
    model_hash: str,
    experiment_hash: str,
) -> dict[str, Any]:
    validate_selected_tree_items(selected, config)
    path = dataset_paths(config)["result_tree_schema"]
    payload = {
        "schema_version": "cylinder_result_tree_v2",
        "model_sha256": model_hash,
        "experiment_sha256": experiment_hash,
        "result_component": config["outputs"]["result_component"],
        "selected_tree_items": selected,
    }
    if path.exists():
        with path.open("r", encoding="utf-8") as handle:
            existing = json.load(handle)
        if existing != payload:
            raise QualityError(f"result-tree schema differs from frozen schema: {path}")
        return existing

    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    try:
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()
    return payload


def load_result_tree_schema(
    config: dict[str, Any],
    expected_model_sha256: str | None = None,
    expected_experiment_sha256: str | None = None,
) -> dict[str, Any] | None:
    path = dataset_paths(config)["result_tree_schema"]
    if not path.exists():
        return None
    with path.open("r", encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise QualityError(f"result-tree schema must be an object: {path}")
    if payload.get("schema_version") != "cylinder_result_tree_v2":
        raise QualityError(
            "incompatible result-tree schema; expected cylinder_result_tree_v2"
        )
    validate_selected_tree_items(payload.get("selected_tree_items", {}), config)
    if expected_model_sha256 and payload.get("model_sha256") != expected_model_sha256:
        raise QualityError("result-tree schema model_sha256 mismatch")
    if (
        expected_experiment_sha256
        and payload.get("experiment_sha256") != expected_experiment_sha256
    ):
        raise QualityError("result-tree schema experiment_sha256 mismatch")
    if payload.get("result_component") != config["outputs"]["result_component"]:
        raise QualityError("result-tree schema component mismatch")
    return payload


def read_metadata(sample_dir: str | Path) -> dict[str, Any]:
    path = Path(sample_dir) / "metadata.json"
    if not path.exists():
        raise FileNotFoundError(f"metadata.json missing: {path}")
    with path.open("r", encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise QualityError(f"metadata.json must contain an object: {path}")
    return payload


def _validate_metadata_identity(
    metadata: dict[str, Any],
    plan_row: dict[str, Any] | None,
    expected_model_sha256: str | None,
    expected_experiment_sha256: str | None,
) -> None:
    if expected_model_sha256 and metadata.get("model_sha256") != expected_model_sha256:
        raise QualityError("metadata model_sha256 mismatch")
    if expected_experiment_sha256 and metadata.get("experiment_sha256") != expected_experiment_sha256:
        raise QualityError("metadata experiment_sha256 mismatch")
    if plan_row is None:
        return
    candidate_id = str(plan_row["candidate_id"])
    if str(metadata.get("candidate_id")) != candidate_id:
        raise QualityError("metadata candidate_id mismatch")
    if str(metadata.get("sample_id")) != candidate_id:
        raise QualityError("metadata sample_id mismatch")
    if str(metadata.get("candidate_role")) != str(plan_row["candidate_role"]):
        raise QualityError("metadata candidate_role mismatch")
    sobol = metadata.get("sobol", {})
    if not isinstance(sobol, dict):
        raise QualityError("metadata sobol block is missing")
    if int(sobol.get("seed", -1)) != int(plan_row["sobol_seed"]):
        raise QualityError("metadata sobol seed mismatch")
    if int(sobol.get("index", -1)) != int(plan_row["sobol_index"]):
        raise QualityError("metadata sobol index mismatch")
    unit_coordinates = sobol.get("unit_coordinates", {})
    if not isinstance(unit_coordinates, dict):
        raise QualityError("metadata Sobol unit coordinates are missing")
    for name in ("u_R", "u_A", "u_rho", "u_L", "u_C", "u_dc"):
        try:
            actual = float(unit_coordinates[name])
            expected = float(plan_row[name])
        except (KeyError, TypeError, ValueError) as exc:
            raise QualityError(f"metadata Sobol coordinate missing or invalid: {name}") from exc
        if not np.isclose(actual, expected, rtol=1e-12, atol=1e-12):
            raise QualityError(f"metadata {name}={actual} differs from plan value {expected}")
    params = metadata.get("parameters_dataset", {})
    for name in ("R", "A", "H", "L", "C", "dc"):
        try:
            actual = float(params[name])
            expected = float(plan_row[name])
        except (KeyError, TypeError, ValueError) as exc:
            raise QualityError(f"metadata parameter missing or invalid: {name}") from exc
        if not np.isclose(actual, expected, rtol=1e-12, atol=1e-12):
            raise QualityError(f"metadata {name}={actual} differs from plan value {expected}")


def _natural_sort_key(text: str) -> list[Any]:
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", text)]
