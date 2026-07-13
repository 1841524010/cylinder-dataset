from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any

from .config import (
    dataset_paths,
    experiment_sha256,
    load_config,
    model_sha256,
    runtime_config_sha256,
)
from .cst_runner import run_child_candidates
from .quality import load_result_tree_schema, strict_validate_sample
from .sampling import generate_candidate_plan, validate_plan_files
from .state import DatasetRunLock, append_simulation_event, candidate_states
from .supervisor import run_supervisor, status_report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="run_dataset.py",
        description="Cylinder metamaterial-coil CST dataset runner",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    preflight = subparsers.add_parser("preflight", help="read-only environment checks")
    _add_config_argument(preflight)

    plan = subparsers.add_parser("plan", help="create the frozen Sobol candidate plan")
    _add_config_argument(plan)
    plan.add_argument(
        "--force-plan",
        action="store_true",
        help="replace an existing plan (review experiment impact before using)",
    )

    status = subparsers.add_parser("status", help="fast resume/status scan")
    _add_config_argument(status)

    simulate = subparsers.add_parser("simulate", help="run supervised CST batches")
    _add_config_argument(simulate)
    simulate.add_argument("--limit", type=_positive_int, help="maximum candidates to launch")
    simulate.add_argument(
        "--dry-run",
        action="store_true",
        help="show the next child chunk without starting CST or writing state",
    )

    inspect = subparsers.add_parser("inspect", help="strictly validate one raw sample")
    _add_config_argument(inspect)
    inspect.add_argument("--candidate-id", required=True)

    retry = subparsers.add_parser(
        "retry-rejected",
        help="explicitly reopen one persistently rejected candidate",
    )
    _add_config_argument(retry)
    retry.add_argument("--candidate-id", required=True)
    retry.add_argument("--reason", required=True)

    child = subparsers.add_parser("_child", help=argparse.SUPPRESS)
    _add_config_argument(child)
    child.add_argument("--candidate-id", action="append", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        config = load_config(args.config)
        if args.command == "preflight":
            return command_preflight(config)
        if args.command == "plan":
            plan, metadata = generate_candidate_plan(config, force=args.force_plan)
            print(
                json.dumps(
                    {
                        "status": "created",
                        "rows": int(len(plan)),
                        "plan_path": str(dataset_paths(config)["plan"]),
                        "plan_sha256": metadata["plan_sha256"],
                        "experiment_sha256": metadata["experiment_sha256"],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        if args.command == "status":
            print(json.dumps(status_report(config), ensure_ascii=False, indent=2))
            return 0
        if args.command == "simulate":
            return run_supervisor(config, limit=args.limit, dry_run=args.dry_run)
        if args.command == "inspect":
            return command_inspect(config, args.candidate_id)
        if args.command == "retry-rejected":
            return command_retry_rejected(config, args.candidate_id, args.reason)
        if args.command == "_child":
            return command_child(config, args.candidate_id)
        raise RuntimeError(f"unhandled command: {args.command}")
    except KeyboardInterrupt:
        print("Interrupted by user.", file=sys.stderr)
        return 130
    except Exception as exc:  # noqa: BLE001 - CLI normalizes errors for batch use.
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


def command_preflight(config: dict[str, Any], compact: bool = False) -> int:
    report = build_preflight_report(config)
    if compact:
        _print_compact_preflight(report)
    else:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 2


def build_preflight_report(config: dict[str, Any]) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    template = Path(config["cst"]["template_path"])
    checks.append(_path_check("CST template", template, expected="file"))

    api_path_value = config["cst"].get("python_api_path")
    if api_path_value:
        api_path = Path(api_path_value)
        checks.append(_path_check("CST Python API path", api_path, expected="directory"))
        if api_path.is_dir() and str(api_path) not in sys.path:
            sys.path.append(str(api_path))
    else:
        checks.append({"name": "CST Python API path", "ok": False, "detail": "not configured"})

    try:
        import cst.interface  # type: ignore  # noqa: F401

        checks.append({"name": "import cst.interface", "ok": True, "detail": "available"})
    except Exception as exc:  # noqa: BLE001 - import diagnostics only; no CST connection.
        checks.append(
            {
                "name": "import cst.interface",
                "ok": False,
                "detail": f"{type(exc).__name__}: {exc}",
            }
        )

    data_root = dataset_paths(config)["root"]
    anchor = _nearest_existing_parent(data_root)
    free_bytes = shutil.disk_usage(anchor).free if anchor else None
    checks.append(
        {
            "name": "dataset root",
            "ok": anchor is not None,
            "detail": str(data_root),
            "nearest_existing_parent": str(anchor) if anchor else None,
            "free_bytes": free_bytes,
        }
    )
    runtime_root = Path(config["cst"]["runtime_dir"])
    runtime_anchor = _nearest_existing_parent(runtime_root)
    checks.append(
        {
            "name": "runtime root",
            "ok": runtime_anchor is not None,
            "detail": str(runtime_root),
            "nearest_existing_parent": str(runtime_anchor) if runtime_anchor else None,
        }
    )

    plan_path = dataset_paths(config)["plan"]
    if plan_path.exists():
        try:
            _, metadata = validate_plan_files(config)
            checks.append(
                {
                    "name": "candidate plan",
                    "ok": True,
                    "detail": str(plan_path),
                    "experiment_sha256": metadata["experiment_sha256"],
                }
            )
        except Exception as exc:  # noqa: BLE001
            checks.append(
                {
                    "name": "candidate plan",
                    "ok": False,
                    "detail": f"{type(exc).__name__}: {exc}",
                }
            )
    else:
        checks.append(
            {
                "name": "candidate plan",
                "ok": True,
                "detail": "not created yet; run plan after reviewing paths",
            }
        )

    model_hash = model_sha256(config) if template.is_file() else None
    report = {
        "read_only": True,
        "config_paths": config["_config_paths"],
        "parameter_order": config["parameters"]["order"],
        "model_sha256": model_hash,
        "experiment_sha256": experiment_sha256(config, model_hash) if model_hash else None,
        "runtime_config_sha256": runtime_config_sha256(config),
        "checks": checks,
        "ok": all(bool(item["ok"]) for item in checks),
    }
    return report


def command_inspect(config: dict[str, Any], candidate_id: str) -> int:
    plan, metadata = validate_plan_files(config)
    matching = plan[plan["candidate_id"].astype(str) == candidate_id]
    if len(matching) != 1:
        raise ValueError(f"candidate_id is not in the frozen plan: {candidate_id}")
    row = _plain_row(matching.iloc[0].to_dict())
    raw_dir = dataset_paths(config)["raw"] / candidate_id
    qa = strict_validate_sample(
        raw_dir,
        config,
        plan_row=row,
        require_metadata=True,
        expected_model_sha256=str(metadata["model_sha256"]),
        expected_experiment_sha256=str(metadata["experiment_sha256"]),
    )
    schema = load_result_tree_schema(config)
    if schema is None:
        raise ValueError("result-tree schema has not been frozen")
    if qa["selected_tree_items"] != schema.get("selected_tree_items"):
        raise ValueError("sample result-tree order differs from frozen schema")
    print(json.dumps({"candidate_id": candidate_id, "qa": qa}, ensure_ascii=False, indent=2))
    return 0


def command_retry_rejected(
    config: dict[str, Any],
    candidate_id: str,
    reason: str,
) -> int:
    if not reason.strip():
        raise ValueError("--reason must contain a non-whitespace explanation")
    plan, metadata = validate_plan_files(config)
    matching = plan[plan["candidate_id"].astype(str) == candidate_id]
    if len(matching) != 1:
        raise ValueError(f"candidate_id is not in the frozen plan: {candidate_id}")
    state = candidate_states(config).get(candidate_id)
    if state is None or not state.rejected:
        raise ValueError(f"candidate is not persistently rejected: {candidate_id}")
    row = _plain_row(matching.iloc[0].to_dict())
    runtime_hash = runtime_config_sha256(config)
    experiment_hash = str(metadata["experiment_sha256"])
    with DatasetRunLock(config, experiment_hash, runtime_hash):
        append_simulation_event(
            config,
            row,
            "reopened",
            experiment_hash=experiment_hash,
            runtime_hash=runtime_hash,
            reason=reason,
        )
    print(json.dumps({"candidate_id": candidate_id, "status": "reopened", "reason": reason}, ensure_ascii=False))
    return 0


def command_child(config: dict[str, Any], candidate_ids: list[str]) -> int:
    plan, metadata = validate_plan_files(config)
    indexed = {
        str(row["candidate_id"]): _plain_row(row)
        for row in plan.to_dict(orient="records")
    }
    missing = [candidate_id for candidate_id in candidate_ids if candidate_id not in indexed]
    if missing:
        raise ValueError(f"candidate IDs are not in the frozen plan: {missing}")
    rows = [indexed[candidate_id] for candidate_id in candidate_ids]
    return run_child_candidates(
        config,
        rows,
        model_hash=str(metadata["model_sha256"]),
        experiment_hash=str(metadata["experiment_sha256"]),
    )


def _add_config_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--config",
        help="YAML override; defaults to configs/dataset.local.yaml when present",
    )


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return parsed


def _path_check(name: str, path: Path, expected: str) -> dict[str, Any]:
    ok = path.is_file() if expected == "file" else path.is_dir()
    return {"name": name, "ok": ok, "detail": str(path), "expected": expected}


def _nearest_existing_parent(path: Path) -> Path | None:
    candidate = path
    while not candidate.exists() and candidate != candidate.parent:
        candidate = candidate.parent
    return candidate if candidate.exists() else None


def _plain_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        str(key): value.item() if hasattr(value, "item") else value
        for key, value in row.items()
    }


def _print_compact_preflight(report: dict[str, Any]) -> None:
    for item in report["checks"]:
        mark = "OK" if item["ok"] else "FAIL"
        name = str(item["name"])
        detail = str(item.get("detail", ""))
        if name == "dataset root" and item.get("free_bytes") is not None:
            free_gb = float(item["free_bytes"]) / (1024**3)
            detail = f"{detail} ({free_gb:.1f} GB free)"
        elif name == "candidate plan" and "not created yet" not in detail:
            detail = "existing plan validated"
        print(f"  [{mark:4}] {name:<22} {detail}", flush=True)
    model_hash = str(report.get("model_sha256") or "")
    experiment_hash = str(report.get("experiment_sha256") or "")
    if model_hash and experiment_hash:
        print(
            f"  Hashes: model={model_hash[:12]}  experiment={experiment_hash[:12]}",
            flush=True,
        )
    print("  Preflight PASS" if report["ok"] else "  Preflight BLOCK", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
