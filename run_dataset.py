from __future__ import annotations

import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from cylinder_coil_dataset.cli import build_preflight_report, main as cli_main  # noqa: E402
from cylinder_coil_dataset.config import dataset_paths, load_config  # noqa: E402
from cylinder_coil_dataset.sampling import (  # noqa: E402
    generate_candidate_plan,
    validate_plan_files,
)
from cylinder_coil_dataset.supervisor import run_supervisor  # noqa: E402


def run_dataset(config_path: str | Path | None = None) -> int:
    """One-click controller: preflight, freeze/reuse the plan, then resume CST."""
    config = load_config(config_path)
    paths = dataset_paths(config)

    report = build_preflight_report(config)
    if not report["ok"]:
        print("Cylinder CST dataset", flush=True)
        print(f"Model     : {config['cst']['template_path']}", flush=True)
        print(f"Output    : {paths['root']}", flush=True)
        print("Preflight : BLOCK", flush=True)
        for item in report["checks"]:
            if not item["ok"]:
                print(f"  - {item['name']}: {item.get('detail', '')}", flush=True)
        print("CST was not started and existing dataset artifacts were not modified.", flush=True)
        return 2

    plan_exists = paths["plan"].is_file()
    metadata_exists = paths["plan_metadata"].is_file()
    if plan_exists and metadata_exists:
        plan, metadata = validate_plan_files(config)
        plan_action = "reuse"
    elif not plan_exists and not metadata_exists:
        existing_artifacts = [
            path
            for path in (
                paths["result_tree_schema"],
                paths["simulation_log"],
            )
            if path.exists()
        ]
        raw_has_samples = paths["raw"].is_dir() and any(paths["raw"].iterdir())
        staging_has_items = paths["staging"].is_dir() and any(paths["staging"].iterdir())
        if raw_has_samples or staging_has_items or existing_artifacts:
            raise RuntimeError(
                "candidate plan is missing but raw samples, staging data, or run state "
                "already exist; "
                "refusing to create a new plan over research artifacts"
            )
        plan, metadata = generate_candidate_plan(config)
        plan_action = "created"
    else:
        raise RuntimeError(
            "candidate plan is incomplete: candidate_plan.csv and plan_metadata.json "
            "must either both exist or both be absent; nothing was overwritten"
        )
    cst_config = config.get("cst", {})
    config_source = config.get("_config_paths", [""])[-1]
    print("Cylinder CST dataset builder", flush=True)
    print(f"Config : {config_source}", flush=True)
    print(f"Output : {paths['root']}", flush=True)
    print(f"Plan   : {plan_action} {paths['plan']}", flush=True)
    print(
        "Supervisor: "
        f"rows=1-{len(plan)}, "
        f"target_valid={int(config['sampling']['target_valid_total'])}, "
        f"chunk_size={int(cst_config.get('child_chunk_size', 5))}, "
        f"pause_every={int(cst_config.get('pause_every_attempts', 0))}, "
        f"pause_seconds={float(cst_config.get('pause_seconds', 0)):g}s, "
        "resource_retry="
        f"{float(cst_config.get('resource_retry_pause_seconds', 60)):g}s, "
        f"resource_failure_limit={int(cst_config.get('resource_failure_limit', 10))}",
        flush=True,
    )
    return run_supervisor(config)


def main(argv: list[str] | None = None) -> int:
    """Run the one-click controller by default; preserve explicit CLI commands."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    try:
        if not arguments or arguments == ["run"]:
            return run_dataset()
        if arguments in (["--help"], ["-h"]):
            print("One-click full run: python run_dataset.py  (or: python run_dataset.py run)\n")
        return cli_main(arguments)
    except KeyboardInterrupt:
        print("\nInterrupted by user. Run run_dataset.py again to resume.", file=sys.stderr)
        return 130
    except Exception as exc:  # noqa: BLE001 - top-level controller error boundary.
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
