from __future__ import annotations

import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from cylinder_coil_dataset.cli import command_preflight, main as cli_main  # noqa: E402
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

    print("=" * 72, flush=True)
    print("Cylinder CST dataset one-click controller", flush=True)
    print(f"Config : {config['_config_paths'][-1]}", flush=True)
    print(f"Model  : {config['cst']['template_path']}", flush=True)
    print(f"Output : {paths['root']}", flush=True)
    print("Mode   : supervised full run with automatic resume", flush=True)
    print("=" * 72, flush=True)

    print("\n[1/3] Read-only preflight", flush=True)
    preflight_code = command_preflight(config)
    if preflight_code != 0:
        print("Preflight failed; candidate plan and CST were not started.", file=sys.stderr)
        return preflight_code

    print("\n[2/3] Candidate plan", flush=True)
    plan_exists = paths["plan"].is_file()
    metadata_exists = paths["plan_metadata"].is_file()
    if plan_exists and metadata_exists:
        plan, metadata = validate_plan_files(config)
        plan_action = "validated and reused"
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
        if raw_has_samples or existing_artifacts:
            raise RuntimeError(
                "candidate plan is missing but raw samples or run state already exist; "
                "refusing to create a new plan over research artifacts"
            )
        plan, metadata = generate_candidate_plan(config)
        plan_action = "created once"
    else:
        raise RuntimeError(
            "candidate plan is incomplete: candidate_plan.csv and plan_metadata.json "
            "must either both exist or both be absent; nothing was overwritten"
        )
    print(
        json.dumps(
            {
                "action": plan_action,
                "rows": int(len(plan)),
                "plan_path": str(paths["plan"]),
                "plan_sha256": metadata["plan_sha256"],
                "experiment_sha256": metadata["experiment_sha256"],
            },
            ensure_ascii=False,
            indent=2,
        ),
        flush=True,
    )

    print("\n[3/3] Start or resume supervised CST simulation", flush=True)
    print("Press Ctrl+C to stop safely; run this file again to resume.\n", flush=True)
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
