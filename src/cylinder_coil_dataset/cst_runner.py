from __future__ import annotations

import gc
import json
import logging
import os
import shutil
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import numpy as np

from .config import dataset_paths, runtime_config_sha256
from .quality import (
    QualityError,
    fast_sample_complete,
    freeze_or_validate_result_tree_schema,
    load_result_tree_schema,
    select_result_tree_items,
    strict_validate_sample,
)
from .sampling import candidate_parameters
from .state import append_simulation_event, atomic_write_json, candidate_states
from .windows_error_mode import disable_windows_error_dialogs


LOGGER = logging.getLogger("cylinder_coil_dataset.cst_runner")
PARAMETER_ORDER = ["R", "A", "H", "L", "C", "dc"]
INFRASTRUCTURE_MARKERS = (
    "license",
    "failed to open the project",
    "initialization failed",
    "connection has been closed",
    "connection was lost to the design environment",
    "cannot be dispatched",
    "could not connect to cst",
    "cst python api is not available",
    "access is denied",
    "permission denied",
    "no space left",
    "disk full",
)
RESOURCE_EXHAUSTION_MARKERS = (
    "not enough memory",
    "out of memory",
    "could not compute preconditioner",
)
EXIT_INFRASTRUCTURE = 75
EXIT_RESOURCE_EXHAUSTED = 76


class SampleRunError(RuntimeError):
    """A candidate-specific simulation or output failure."""


class InfrastructureError(RuntimeError):
    """A machine, CST API, license, path or filesystem failure."""


class ResourceExhaustedError(InfrastructureError):
    """A fatal RAM or solver-resource shortage that should stop the batch."""


class DataConflictError(InfrastructureError):
    """Existing raw data conflicts with the frozen experiment."""


class CSTBatchRunner:
    """Own one CST Design Environment and run isolated candidate projects."""

    def __init__(
        self,
        config: dict[str, Any],
        model_hash: str,
        experiment_hash: str,
    ) -> None:
        self.config = config
        self.cst_cfg = config["cst"]
        self.paths = dataset_paths(config)
        self.model_hash = model_hash
        self.experiment_hash = experiment_hash
        self.runtime_hash = runtime_config_sha256(config)
        self.env = None
        self.mws = None

    def __enter__(self) -> "CSTBatchRunner":
        self.connect_environment()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close_environment()

    def connect_environment(self) -> None:
        disable_windows_error_dialogs()
        api_path = self.cst_cfg.get("python_api_path")
        if api_path and str(api_path) not in sys.path:
            sys.path.append(str(api_path))
        try:
            import cst.interface  # type: ignore
        except ImportError as exc:
            raise InfrastructureError(
                "CST Python API is not available; check cst.python_api_path"
            ) from exc
        try:
            self.env = cst.interface.DesignEnvironment()
        except Exception as exc:  # noqa: BLE001 - normalize vendor API failures.
            raise InfrastructureError(f"could not connect to CST Design Environment: {exc}") from exc

    def close_environment(self) -> None:
        self.close_project()
        if self.env is not None:
            try:
                self.env.close()
            except Exception:  # noqa: BLE001 - cleanup must not hide the prior failure.
                LOGGER.exception("failed to close CST Design Environment")
            finally:
                self.env = None

    def restart_environment(self, pause_seconds: float = 0.0) -> None:
        self.close_environment()
        if pause_seconds > 0:
            time.sleep(pause_seconds)
        self.connect_environment()

    def close_project(self) -> None:
        if self.mws is not None:
            try:
                self.mws.close()
            except Exception:  # noqa: BLE001
                LOGGER.exception("failed to close CST project")
            finally:
                self.mws = None

    def run_candidate(self, row: dict[str, Any], attempt_number: int) -> dict[str, Any]:
        candidate_id = str(row["candidate_id"])
        target_dir = self.paths["raw"] / candidate_id
        expected_schema = load_result_tree_schema(
            self.config,
            expected_model_sha256=self.model_hash,
            expected_experiment_sha256=self.experiment_hash,
        )
        if target_dir.exists():
            complete, reason = fast_sample_complete(
                target_dir,
                self.config,
                row,
                self.model_hash,
                self.experiment_hash,
                expected_schema,
            )
            if complete:
                with (target_dir / "metadata.json").open("r", encoding="utf-8") as handle:
                    return json.load(handle)
            raise DataConflictError(
                f"existing raw sample is not safely reusable: {target_dir}; {reason}"
            )

        self.paths["raw"].mkdir(parents=True, exist_ok=True)
        self.paths["staging"].mkdir(parents=True, exist_ok=True)
        runtime_root = Path(self.cst_cfg["runtime_dir"])
        runtime_root.mkdir(parents=True, exist_ok=True)
        self._cleanup_candidate_staging(candidate_id)
        self._cleanup_candidate_runtime(candidate_id, runtime_root)

        unique = f"{candidate_id}_attempt{attempt_number}_{os.getpid()}_{uuid.uuid4().hex[:8]}"
        stage_dir = self.paths["staging"] / unique
        work_dir = runtime_root / unique
        stage_dir.mkdir(parents=True, exist_ok=False)
        work_dir.mkdir(parents=True, exist_ok=False)
        started_at = datetime.now(timezone.utc).isoformat()
        published = False
        try:
            append_simulation_event(
                self.config,
                row,
                "open_project",
                attempt_number=attempt_number,
                experiment_hash=self.experiment_hash,
                runtime_hash=self.runtime_hash,
            )
            work_project = work_dir / f"{candidate_id}.cst"
            shutil.copy2(Path(self.cst_cfg["template_path"]), work_project)
            self._open_project(work_project)
            append_simulation_event(
                self.config,
                row,
                "set_parameters",
                attempt_number=attempt_number,
                experiment_hash=self.experiment_hash,
                runtime_hash=self.runtime_hash,
            )
            dataset_params, cst_params = self._set_parameters(row)
            if bool(self.cst_cfg.get("set_frequency_before_solve", True)):
                append_simulation_event(
                    self.config,
                    row,
                    "set_frequency",
                    attempt_number=attempt_number,
                    experiment_hash=self.experiment_hash,
                    runtime_hash=self.runtime_hash,
                )
                self._set_frequency_range()
            append_simulation_event(
                self.config,
                row,
                "solver_start",
                attempt_number=attempt_number,
                experiment_hash=self.experiment_hash,
                runtime_hash=self.runtime_hash,
            )
            if not self._run_solver():
                raise SampleRunError("CST solver reported failure")
            self._update_probe_interpolation_settings()
            append_simulation_event(
                self.config,
                row,
                "export_results",
                attempt_number=attempt_number,
                experiment_hash=self.experiment_hash,
                runtime_hash=self.runtime_hash,
            )
            selected, cst_version = self._export_all_probes(stage_dir, work_dir)
            _write_selected_tree_files(stage_dir, selected)
            append_simulation_event(
                self.config,
                row,
                "validate_results",
                attempt_number=attempt_number,
                experiment_hash=self.experiment_hash,
                runtime_hash=self.runtime_hash,
            )
            qa = strict_validate_sample(stage_dir, self.config, plan_row=row)
            # Freeze the result-tree order only after the first sample passes
            # numeric and structural QA, so a bad export cannot define schema.
            freeze_or_validate_result_tree_schema(
                self.config,
                selected,
                self.model_hash,
                self.experiment_hash,
            )
            if not bool(self.cst_cfg.get("write_result_tree_debug", False)):
                (stage_dir / "available_0d_1d_tree_items.txt").unlink(missing_ok=True)
            qa_metadata = _qa_metadata(qa)
            metadata = {
                "schema_version": "cylinder_sample_v2",
                "sample_id": candidate_id,
                "candidate_id": candidate_id,
                "status": "valid",
                "parameter_order": PARAMETER_ORDER,
                "parameter_units": dict(self.config["parameters"]["units"]),
                "parameters_dataset": dataset_params,
                "parameters_cst": cst_params,
                "rho": float(row["rho"]),
                "sobol_seed": int(row["sobol_seed"]),
                "sobol_index": int(row["sobol_index"]),
                "candidate_role": str(row["candidate_role"]),
                "sobol": {
                    "seed": int(row["sobol_seed"]),
                    "index": int(row["sobol_index"]),
                    "dimension_order": list(self.config["sampling"]["dimension_order"]),
                    "unit_coordinates": {
                        name: float(row[name])
                        for name in self.config["sampling"]["dimension_order"]
                    },
                },
                "model_path": str(Path(self.cst_cfg["template_path"]).resolve()),
                "model_sha256": self.model_hash,
                "experiment_sha256": self.experiment_hash,
                "runtime_config_sha256": self.runtime_hash,
                "frequency": dict(self.config["frequency"]),
                "export": {
                    "result_component": self.config["outputs"]["result_component"],
                    "selected_tree_items": selected,
                    "resampled": False,
                },
                "output_shape": qa_metadata["output_shape"],
                "qa": qa_metadata,
                "started_at": started_at,
                "completed_at": datetime.now(timezone.utc).isoformat(),
                "cst_version": cst_version,
            }
            atomic_write_json(stage_dir / "metadata.json", metadata)
            if target_dir.exists():
                raise DataConflictError(f"raw sample appeared during publish: {target_dir}")
            os.replace(stage_dir, target_dir)
            published = True
            return metadata
        except (QualityError, SampleRunError) as exc:
            self._persist_failure_diagnostics(stage_dir, candidate_id, attempt_number, exc)
            raise
        except (OSError, PermissionError) as exc:
            raise InfrastructureError(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - classify vendor exceptions at the boundary.
            classified = classify_exception(exc)
            if isinstance(classified, SampleRunError):
                self._persist_failure_diagnostics(
                    stage_dir,
                    candidate_id,
                    attempt_number,
                    classified,
                )
            raise classified from exc
        finally:
            self.close_project()
            _best_effort_remove_tree(work_dir, runtime_root)
            if not published:
                _best_effort_remove_tree(stage_dir, self.paths["staging"])

    def _open_project(self, project_path: Path) -> None:
        if self.env is None:
            raise InfrastructureError("CST Design Environment is not connected")
        try:
            if hasattr(self.env, "open_project"):
                self.mws = self.env.open_project(str(project_path.resolve()))
            else:
                self.mws = self.env.new_mws()
                if not hasattr(self.mws, "open"):
                    raise InfrastructureError("CST API does not expose open_project/open")
                self.mws.open(str(project_path.resolve()))
        except Exception as exc:  # noqa: BLE001
            raise InfrastructureError(f"failed to open the project: {exc}") from exc

    def _set_parameters(self, row: dict[str, Any]) -> tuple[dict[str, float], dict[str, float]]:
        if self.mws is None:
            raise InfrastructureError("CST project is not open")
        dataset_params = candidate_parameters(row)
        if int(round(dataset_params["A"])) not in (4, 8, 12, 16):
            raise SampleRunError(f"A must be one of 4/8/12/16, got {dataset_params['A']}")
        cst_params: dict[str, float] = {}
        for name in PARAMETER_ORDER:
            spec = self.config["parameters"]["cst"][name]
            value = float(dataset_params[name]) * float(spec["scale"])
            cst_name = str(spec["name"])
            self.mws.model3d.StoreDoubleParameter(cst_name, value)
            cst_params[cst_name] = value
        return dataset_params, cst_params

    def _set_frequency_range(self) -> None:
        frequency = self.config["frequency"]
        start = float(frequency["start_mhz"])
        stop = float(frequency["stop_mhz"])
        points = int(frequency["points"])
        unit = str(self.cst_cfg.get("frequency_unit", "MHz"))
        script = f'''With Units
    .Frequency "{unit}"
End With
With Solver
    .FrequencyRange "{start}", "{stop}"
End With
With FDSolver
    .SetNumberOfResultDataSamples {points}
    .SetResultDataSamplingMode "Frequency (linear)"
End With
'''
        self._add_model3d_history("Configure cylinder dataset frequency grid", script)

    def _update_probe_interpolation_settings(self) -> None:
        points = int(self.config["frequency"]["points"])
        script = f'''Sub Main
With FDSolver
    .SetNumberOfResultDataSamples {points}
    .SetResultDataSamplingMode "Frequency (linear)"
    .UpdateInterpolationSettings "1D Results/Probes"
End With
End Sub
'''
        self._execute_vba(script)

    def _run_solver(self) -> bool:
        if self.mws is None:
            raise InfrastructureError("CST project is not open")
        return bool(self.mws.model3d.run_solver())

    def _export_all_probes(
        self,
        stage_dir: Path,
        work_dir: Path,
    ) -> tuple[dict[str, list[str]], Any]:
        api_path = self.cst_cfg.get("python_api_path")
        if api_path and str(api_path) not in sys.path:
            sys.path.append(str(api_path))
        try:
            import cst.results  # type: ignore
        except ImportError as exc:
            raise InfrastructureError("cst.results is required for export_method=results_api") from exc

        cache_project = work_dir / str(self.cst_cfg.get("results_cache_filename", "results_cache.cst"))
        self._save_project(cache_project)
        project = None
        module = None
        selected: dict[str, list[str]] = {}
        try:
            project = _open_results_project(cst.results, cache_project)
            module = project.get_3d()
            tree_items = list(module.get_tree_items("0D/1D"))
            (stage_dir / "available_0d_1d_tree_items.txt").write_text(
                "\n".join(str(item) for item in tree_items) + "\n",
                encoding="utf-8",
            )
            for field_name in ("h", "e"):
                items = select_result_tree_items(tree_items, field_name, self.config)
                selected[field_name] = items
                template = self.config["outputs"]["fields"][field_name]["output_template"]
                for index, tree_path in enumerate(items, start=1):
                    output_path = stage_dir / str(template).format(
                        index=index,
                        index03=f"{index:03d}",
                    )
                    self._export_result_item(module, tree_path, output_path)
            version = _read_cst_version(cst.results)
            return selected, version
        finally:
            module = None
            if project is not None and hasattr(project, "close"):
                try:
                    project.close()
                except Exception:  # noqa: BLE001
                    LOGGER.warning("could not close CST results project: %s", cache_project)
            project = None
            gc.collect()

    def _export_result_item(self, module, tree_path: str, output_path: Path) -> None:
        run_ids = list(module.get_run_ids(tree_path))
        run_id = run_ids[-1] if run_ids else 0
        item = module.get_result_item(tree_path, run_id)
        xdata = list(item.get_xdata())
        ydata = list(item.get_ydata())
        if len(xdata) != len(ydata):
            raise SampleRunError(
                f"result length mismatch for {tree_path}: x={len(xdata)} y={len(ydata)}"
            )
        x = np.asarray([_to_number(value) for value in xdata], dtype=np.float64)
        y = np.asarray([_to_number(value) for value in ydata], dtype=np.float64)
        expected = np.linspace(
            float(self.config["frequency"]["start_mhz"]),
            float(self.config["frequency"]["stop_mhz"]),
            int(self.config["frequency"]["points"]),
            dtype=np.float64,
        )
        tolerance = float(self.config["frequency"]["tolerance_mhz"])
        if x.shape != expected.shape or not np.allclose(x, expected, rtol=0.0, atol=tolerance):
            raise SampleRunError(
                f"{tree_path} did not export the required 0-200 MHz, 2001-point grid; no resampling applied"
            )
        if not np.isfinite(y).all():
            raise SampleRunError(f"{tree_path} contains non-finite values")

        output_path.parent.mkdir(parents=True, exist_ok=True)
        with output_path.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write("Frequency / MHz\tAbs\n")
            handle.write("----------------------------------------\n")
            for frequency, value in zip(x, y):
                handle.write(f"{frequency:.10g}\t{value:.17g}\n")

    def _execute_vba(self, script: str) -> None:
        if self.mws is None:
            raise InfrastructureError("CST project is not open")
        execute = getattr(self.mws.model3d, "_execute_vba_code", None)
        if not callable(execute):
            raise InfrastructureError("CST model3d API does not expose _execute_vba_code")
        execute(script)

    def _add_model3d_history(self, label: str, script: str) -> None:
        if self.mws is None:
            raise InfrastructureError("CST project is not open")
        add_to_history = getattr(self.mws.model3d, "add_to_history", None)
        if not callable(add_to_history):
            raise InfrastructureError("CST model3d API does not expose add_to_history")
        add_to_history(label, script)

    def _save_project(self, path: Path) -> None:
        if self.mws is None:
            raise InfrastructureError("CST project is not open")
        self.mws.save(str(path.resolve()), allow_overwrite=True)

    def _cleanup_candidate_staging(self, candidate_id: str) -> None:
        root = self.paths["staging"]
        if not root.exists():
            return
        for path in root.iterdir():
            if path.is_dir() and path.name.startswith(f"{candidate_id}_attempt"):
                _safe_remove_tree(path, root)

    def _cleanup_candidate_runtime(self, candidate_id: str, runtime_root: Path) -> None:
        for path in runtime_root.iterdir():
            if path.is_dir() and path.name.startswith(f"{candidate_id}_attempt"):
                _safe_remove_tree(path, runtime_root)

    def _persist_failure_diagnostics(
        self,
        stage_dir: Path,
        candidate_id: str,
        attempt_number: int,
        error: Exception,
    ) -> None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        target = (
            self.paths["diagnostics"]
            / f"{candidate_id}_attempt{attempt_number}_{stamp}_{os.getpid()}"
        )
        target.mkdir(parents=True, exist_ok=True)
        for name in (
            "available_0d_1d_tree_items.txt",
            "selected_h_tree_items.txt",
            "selected_e_tree_items.txt",
        ):
            source = stage_dir / name
            if source.is_file():
                shutil.copy2(source, target / name)
        atomic_write_json(
            target / "error.json",
            {
                "candidate_id": candidate_id,
                "attempt_number": int(attempt_number),
                "error_type": type(error).__name__,
                "error": str(error),
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )


def run_child_candidates(
    config: dict[str, Any],
    rows: Iterable[dict[str, Any]],
    model_hash: str,
    experiment_hash: str,
) -> int:
    """Run a supervised child chunk. Return 75 for infrastructure failure."""
    row_list = [dict(row) for row in rows]
    if not row_list:
        return 0
    runtime_hash = runtime_config_sha256(config)
    try:
        runner = CSTBatchRunner(config, model_hash=model_hash, experiment_hash=experiment_hash)
        runner.connect_environment()
    except Exception as exc:  # noqa: BLE001
        classified = classify_exception(exc)
        append_simulation_event(
            config,
            row_list[0],
            "infrastructure_error",
            error_type=type(classified).__name__,
            error=str(classified),
            experiment_hash=experiment_hash,
            runtime_hash=runtime_hash,
        )
        return (
            EXIT_RESOURCE_EXHAUSTED
            if isinstance(classified, ResourceExhaustedError)
            else EXIT_INFRASTRUCTURE
        )

    try:
        for row in row_list:
            states = candidate_states(config)
            state = states.get(str(row["candidate_id"]))
            existing_attempts = state.attempts if state else 0
            maximum = int(config["cst"]["max_candidate_attempts"])
            per_child = int(config["cst"]["attempts_per_child"])
            allowed = max(0, min(per_child, maximum - existing_attempts))
            for local_attempt in range(allowed):
                attempt_number = existing_attempts + local_attempt + 1
                append_simulation_event(
                    config,
                    row,
                    "attempt_start",
                    attempt_number=attempt_number,
                    experiment_hash=experiment_hash,
                    runtime_hash=runtime_hash,
                )
                try:
                    runner.run_candidate(row, attempt_number=attempt_number)
                except Exception as exc:  # noqa: BLE001
                    classified = classify_exception(exc)
                    if isinstance(classified, InfrastructureError):
                        append_simulation_event(
                            config,
                            row,
                            "infrastructure_error",
                            attempt_number=attempt_number,
                            error_type=type(classified).__name__,
                            error=str(classified),
                            experiment_hash=experiment_hash,
                            runtime_hash=runtime_hash,
                        )
                        return (
                            EXIT_RESOURCE_EXHAUSTED
                            if isinstance(classified, ResourceExhaustedError)
                            else EXIT_INFRASTRUCTURE
                        )
                    append_simulation_event(
                        config,
                        row,
                        "sample_error",
                        attempt_number=attempt_number,
                        error_type=type(classified).__name__,
                        error=str(classified),
                        experiment_hash=experiment_hash,
                        runtime_hash=runtime_hash,
                    )
                    if local_attempt + 1 < allowed:
                        runner.restart_environment(
                            float(config["cst"].get("retry_pause_seconds", 0))
                        )
                    continue
                except BaseException as exc:
                    append_simulation_event(
                        config,
                        row,
                        "interrupted",
                        attempt_number=attempt_number,
                        error_type=type(exc).__name__,
                        error=str(exc),
                        experiment_hash=experiment_hash,
                        runtime_hash=runtime_hash,
                    )
                    raise
                append_simulation_event(
                    config,
                    row,
                    "ok",
                    attempt_number=attempt_number,
                    experiment_hash=experiment_hash,
                    runtime_hash=runtime_hash,
                )
                break
    finally:
        runner.close_environment()
    return 0


def classify_exception(exc: Exception) -> Exception:
    if isinstance(exc, (InfrastructureError, SampleRunError, QualityError)):
        return exc
    text = " ".join(str(exc).lower().split())
    if any(marker in text for marker in RESOURCE_EXHAUSTION_MARKERS):
        return ResourceExhaustedError(str(exc))
    if isinstance(exc, (FileNotFoundError, PermissionError, OSError)):
        return InfrastructureError(str(exc))
    if any(marker in text for marker in INFRASTRUCTURE_MARKERS):
        return InfrastructureError(str(exc))
    return SampleRunError(str(exc))


def _write_selected_tree_files(stage_dir: Path, selected: dict[str, list[str]]) -> None:
    for field_name in ("h", "e"):
        (stage_dir / f"selected_{field_name}_tree_items.txt").write_text(
            "\n".join(selected[field_name]) + "\n",
            encoding="utf-8",
        )


def _qa_metadata(qa: dict[str, Any]) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for field_name, summary in qa["fields"].items():
        fields[field_name] = {
            key: value
            for key, value in summary.items()
            if key != "files"
        }
    return {
        "strict_passed": True,
        "output_dim": int(qa["output_dim"]),
        "output_shape": qa["output_shape"],
        "fields": fields,
        "files": qa["files"],
    }


def _open_results_project(results_module, cache_project: Path):
    try:
        return results_module.ProjectFile(str(cache_project), allow_interactive=True)
    except TypeError:
        return results_module.ProjectFile(str(cache_project))


def _read_cst_version(results_module) -> Any:
    try:
        if hasattr(results_module, "get_version_info"):
            value = results_module.get_version_info()
            if isinstance(value, (str, int, float, bool, list, dict, type(None))):
                return value
            return str(value)
    except Exception:  # noqa: BLE001 - version metadata is optional.
        return None
    return None


def _to_number(value: Any) -> float:
    if hasattr(value, "value"):
        value = value.value
    if isinstance(value, complex):
        return float(abs(value))
    return float(value)


def _safe_remove_tree(path: Path, allowed_root: Path) -> None:
    try:
        resolved = path.resolve()
        root = allowed_root.resolve()
        if resolved == root or not resolved.is_relative_to(root):
            raise RuntimeError(f"refusing to remove path outside allowed root: {resolved}")
        shutil.rmtree(resolved, ignore_errors=False)
    except FileNotFoundError:
        return


def _best_effort_remove_tree(path: Path, allowed_root: Path) -> None:
    for attempt in range(1, 7):
        try:
            _safe_remove_tree(path, allowed_root)
            return
        except OSError:
            if attempt == 6:
                LOGGER.exception("failed to remove temporary directory: %s", path)
                return
            time.sleep(1.0)
