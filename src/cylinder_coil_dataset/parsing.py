from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np


NUMERIC_SPLIT_RE = re.compile(r"[,\s]+")


@dataclass(frozen=True)
class FieldData:
    frequency_mhz: np.ndarray
    values: np.ndarray
    files: tuple[str, ...]


def expected_frequency_axis(frequency_cfg: dict[str, Any]) -> np.ndarray:
    return np.linspace(
        float(frequency_cfg["start_mhz"]),
        float(frequency_cfg["stop_mhz"]),
        int(frequency_cfg["points"]),
        dtype=np.float64,
    )


def read_numeric_table(path: str | Path) -> np.ndarray:
    """Read numeric rows from a CST-style text export, skipping headers."""
    rows: list[list[float]] = []
    with Path(path).open("r", encoding="utf-8", errors="ignore") as handle:
        for line in handle:
            tokens = [token for token in NUMERIC_SPLIT_RE.split(line.strip()) if token]
            if not tokens:
                continue
            try:
                row = [float(token) for token in tokens]
            except ValueError:
                continue
            rows.append(row)

    if not rows:
        raise ValueError(f"no numeric rows found in {path}")
    widths = {len(row) for row in rows}
    if widths != {2}:
        raise ValueError(f"expected exactly two numeric columns in {path}, got widths={sorted(widths)}")
    return np.asarray(rows, dtype=np.float64)


def read_probe_file(
    path: str | Path,
    frequency_cfg: dict[str, Any],
    strict: bool = True,
) -> tuple[np.ndarray, np.ndarray]:
    table = read_numeric_table(path)
    frequency = table[:, 0]
    values = table[:, 1]
    if strict:
        validate_frequency_axis(frequency, frequency_cfg, path)
    return frequency, values


def validate_frequency_axis(
    frequency: np.ndarray,
    frequency_cfg: dict[str, Any],
    path: str | Path = "frequency axis",
) -> None:
    expected = expected_frequency_axis(frequency_cfg)
    if frequency.shape != expected.shape:
        raise ValueError(
            f"{path} expected {expected.shape[0]} frequency points, got {frequency.shape[0]}"
        )
    if not np.isfinite(frequency).all():
        raise ValueError(f"{path} frequency axis contains NaN or Inf")
    if np.any(np.diff(frequency) <= 0.0):
        raise ValueError(f"{path} frequency axis must be strictly increasing")
    tolerance = float(frequency_cfg.get("tolerance_mhz", 1.0e-6))
    max_error = float(np.max(np.abs(frequency - expected)))
    if max_error > tolerance:
        raise ValueError(f"{path} frequency max error {max_error:.9g} MHz > {tolerance:.9g}")


def expected_probe_paths(
    sample_dir: str | Path,
    config: dict[str, Any],
    field_name: str,
) -> list[Path]:
    root = Path(sample_dir)
    field_cfg = config["outputs"]["fields"][field_name]
    template = str(field_cfg["output_template"])
    count = int(field_cfg["expected_probes"])
    return [
        root / template.format(index=index, index03=f"{index:03d}")
        for index in range(1, count + 1)
    ]


def load_field_data(
    sample_dir: str | Path,
    config: dict[str, Any],
    field_name: str,
    strict: bool = True,
) -> FieldData:
    paths = expected_probe_paths(sample_dir, config, field_name)
    frequency_ref: np.ndarray | None = None
    values: list[np.ndarray] = []
    files: list[str] = []
    for path in paths:
        if not path.exists():
            raise FileNotFoundError(f"expected probe output missing: {path}")
        if path.stat().st_size <= 0:
            raise ValueError(f"probe output is empty: {path}")
        frequency, probe_values = read_probe_file(path, config["frequency"], strict=strict)
        if frequency_ref is None:
            frequency_ref = frequency
        elif frequency_ref.shape != frequency.shape or not np.allclose(
            frequency_ref,
            frequency,
            rtol=0.0,
            atol=float(config["frequency"].get("tolerance_mhz", 1.0e-6)),
        ):
            raise ValueError(f"frequency axis mismatch in {path}")
        values.append(probe_values)
        files.append(str(path))

    if frequency_ref is None:
        raise FileNotFoundError(f"no {field_name.upper()} probe files in {sample_dir}")
    matrix = np.stack(values, axis=0).astype(np.float64, copy=False)
    expected_shape = (
        int(config["outputs"]["fields"][field_name]["expected_probes"]),
        int(config["frequency"]["points"]),
    )
    if strict and matrix.shape != expected_shape:
        raise ValueError(
            f"{field_name.upper()} output shape must be {expected_shape}, got {matrix.shape}"
        )
    return FieldData(frequency_ref, matrix, tuple(files))


def load_sample_output(
    sample_dir: str | Path,
    config: dict[str, Any],
    strict: bool | None = None,
) -> tuple[np.ndarray, dict[str, Any]]:
    if strict is None:
        strict = bool(config.get("dataset", {}).get("strict", True))

    vectors: list[np.ndarray] = []
    summary: dict[str, Any] = {"fields": {}}
    frequency_ref: np.ndarray | None = None
    for field_name in ("h", "e"):
        field = load_field_data(sample_dir, config, field_name, strict=strict)
        if frequency_ref is None:
            frequency_ref = field.frequency_mhz
        elif not np.allclose(
            frequency_ref,
            field.frequency_mhz,
            rtol=0.0,
            atol=float(config["frequency"].get("tolerance_mhz", 1.0e-6)),
        ):
            raise ValueError(f"frequency axis mismatch between H and E in {sample_dir}")
        vectors.append(field.values.reshape(-1))
        summary["fields"][field_name] = {
            "num_probes": int(field.values.shape[0]),
            "num_frequency_points": int(field.values.shape[1]),
            "files": field.files,
            "minimum": float(np.min(field.values)),
            "maximum": float(np.max(field.values)),
            "mean": float(np.mean(field.values)),
            "std": float(np.std(field.values)),
        }

    flat = np.concatenate(vectors).astype(np.float64, copy=False)
    summary["output_dim"] = int(flat.size)
    summary["frequency_points"] = int(frequency_ref.size) if frequency_ref is not None else 0
    return flat, summary
