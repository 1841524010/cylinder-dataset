from __future__ import annotations

from pathlib import Path

import run_dataset as controller


def _config(tmp_path: Path) -> dict:
    return {
        "_config_paths": [str(tmp_path / "configs" / "dataset.local.yaml")],
        "cst": {"template_path": str(tmp_path / "cylinder.cst")},
        "sampling": {"target_valid_total": 12000},
    }


def _paths(tmp_path: Path) -> dict[str, Path]:
    root = tmp_path / "dataset"
    return {
        "root": root,
        "plan": root / "plans" / "candidate_plan.csv",
        "plan_metadata": root / "plans" / "plan_metadata.json",
        "result_tree_schema": root / "plans" / "result_tree_schema.json",
        "raw": root / "raw",
        "staging": root / ".staging",
        "simulation_log": root / "logs" / "simulation_log.csv",
    }


def _metadata() -> dict[str, str]:
    return {
        "plan_sha256": "plan-hash",
        "experiment_sha256": "experiment-hash",
    }


def test_no_arguments_create_plan_once_then_start_supervisor(
    monkeypatch,
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    paths = _paths(tmp_path)
    calls: list[str] = []

    monkeypatch.setattr(controller, "load_config", lambda _path=None: config)
    monkeypatch.setattr(controller, "dataset_paths", lambda _config: paths)
    monkeypatch.setattr(controller, "build_preflight_report", lambda _config: {"ok": True, "checks": []})
    monkeypatch.setattr(
        controller,
        "generate_candidate_plan",
        lambda _config: (calls.append("generate") or [object()], _metadata()),
    )
    monkeypatch.setattr(
        controller,
        "validate_plan_files",
        lambda _config: (_ for _ in ()).throw(AssertionError("must not validate absent plan")),
    )
    monkeypatch.setattr(
        controller,
        "run_supervisor",
        lambda _config: calls.append("supervisor") or 0,
    )

    assert controller.main([]) == 0
    assert calls == ["generate", "supervisor"]


def test_existing_plan_is_validated_and_reused(monkeypatch, capsys, tmp_path: Path) -> None:
    config = _config(tmp_path)
    paths = _paths(tmp_path)
    paths["plan"].parent.mkdir(parents=True)
    paths["plan"].write_text("plan", encoding="utf-8")
    paths["plan_metadata"].write_text("{}", encoding="utf-8")
    calls: list[str] = []

    monkeypatch.setattr(controller, "load_config", lambda _path=None: config)
    monkeypatch.setattr(controller, "dataset_paths", lambda _config: paths)
    monkeypatch.setattr(controller, "build_preflight_report", lambda _config: {"ok": True, "checks": []})
    monkeypatch.setattr(
        controller,
        "generate_candidate_plan",
        lambda _config: (_ for _ in ()).throw(AssertionError("must not replace existing plan")),
    )
    monkeypatch.setattr(
        controller,
        "validate_plan_files",
        lambda _config: (calls.append("validate") or [object()], _metadata()),
    )
    monkeypatch.setattr(
        controller,
        "run_supervisor",
        lambda _config: calls.append("supervisor") or 0,
    )

    assert controller.main(["run"]) == 0
    assert calls == ["validate", "supervisor"]
    output = capsys.readouterr().out
    assert "Cylinder CST dataset builder" in output
    assert f"Config : {config['_config_paths'][-1]}" in output
    assert f"Output : {paths['root']}" in output
    assert f"Plan   : reuse {paths['plan']}" in output
    assert "Supervisor: rows=1-1, target_valid=12000" in output
    assert "chunk_size=5" in output
    assert "resource_retry=60s, resource_failure_limit=10" in output
    assert "Resume" not in output


def test_failed_preflight_does_not_create_plan_or_start_cst(
    monkeypatch,
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    paths = _paths(tmp_path)
    monkeypatch.setattr(controller, "load_config", lambda _path=None: config)
    monkeypatch.setattr(controller, "dataset_paths", lambda _config: paths)
    monkeypatch.setattr(
        controller,
        "build_preflight_report",
        lambda _config: {
            "ok": False,
            "checks": [{"name": "candidate plan", "ok": False, "detail": "incompatible v1"}],
        },
    )
    monkeypatch.setattr(
        controller,
        "generate_candidate_plan",
        lambda _config: (_ for _ in ()).throw(AssertionError("must not generate")),
    )
    monkeypatch.setattr(
        controller,
        "run_supervisor",
        lambda _config: (_ for _ in ()).throw(AssertionError("must not start CST")),
    )

    assert controller.main([]) == 2


def test_missing_plan_with_existing_raw_data_is_not_recreated(
    monkeypatch,
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    paths = _paths(tmp_path)
    sample = paths["raw"] / "sample_000001"
    sample.mkdir(parents=True)
    monkeypatch.setattr(controller, "load_config", lambda _path=None: config)
    monkeypatch.setattr(controller, "dataset_paths", lambda _config: paths)
    monkeypatch.setattr(controller, "build_preflight_report", lambda _config: {"ok": True, "checks": []})
    monkeypatch.setattr(
        controller,
        "generate_candidate_plan",
        lambda _config: (_ for _ in ()).throw(AssertionError("must preserve raw artifacts")),
    )
    monkeypatch.setattr(
        controller,
        "run_supervisor",
        lambda _config: (_ for _ in ()).throw(AssertionError("must not start CST")),
    )

    assert controller.main([]) == 2


def test_missing_plan_with_existing_staging_data_is_not_recreated(
    monkeypatch,
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    paths = _paths(tmp_path)
    (paths["staging"] / "sample_000001_attempt1_deadbeef").mkdir(parents=True)
    monkeypatch.setattr(controller, "load_config", lambda _path=None: config)
    monkeypatch.setattr(controller, "dataset_paths", lambda _config: paths)
    monkeypatch.setattr(
        controller,
        "build_preflight_report",
        lambda _config: {"ok": True, "checks": []},
    )
    monkeypatch.setattr(
        controller,
        "generate_candidate_plan",
        lambda _config: (_ for _ in ()).throw(
            AssertionError("must preserve staging artifacts")
        ),
    )
    monkeypatch.setattr(
        controller,
        "run_supervisor",
        lambda _config: (_ for _ in ()).throw(AssertionError("must not start CST")),
    )

    assert controller.main([]) == 2


def test_explicit_cli_command_is_forwarded(monkeypatch) -> None:
    captured: list[list[str]] = []
    monkeypatch.setattr(controller, "cli_main", lambda argv: captured.append(argv) or 0)
    assert controller.main(["status", "--config", "custom.yaml"]) == 0
    assert captured == [["status", "--config", "custom.yaml"]]
