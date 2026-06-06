from __future__ import annotations

from copy import deepcopy
import json
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any

import yaml

from needletail.generator import NeedleTailGenerator

from .candidate import FEASIBLE, GEOMETRY_INVALID, GEOMETRY_ONLY, MESH_FAILED, NOT_CONVERGED, SOLVER_FAILED, TrialResult, utc_now, write_trial_result
from .constraints import ConstraintSet
from .convergence import check_force_convergence
from .objectives import evaluate_aerodynamic_power, geometry_proxy_objective, infeasible_penalty
from .search_space import SearchSpace


def relative_to_project(path: Path, project_root: Path) -> str:
    try:
        return str(path.resolve().relative_to(project_root.resolve())).replace("\\", "/")
    except ValueError:
        return str(path.resolve()).replace("\\", "/")


def wsl_path(path: Path) -> str:
    resolved = path.resolve()
    drive = resolved.drive.rstrip(":").lower()
    if not drive:
        return resolved.as_posix()
    relative = resolved.relative_to(resolved.anchor).as_posix()
    return f"/mnt/{drive}/{relative}"


def assert_under(path: Path, root: Path) -> None:
    resolved = path.resolve()
    root_resolved = root.resolve()
    if not resolved.is_relative_to(root_resolved):
        raise ValueError(f"Refusing to operate outside {root_resolved}: {resolved}")


def clean_openfoam_runtime(case_dir: Path) -> None:
    for path in case_dir.iterdir():
        if path.name == "0" or path.name in {"constant", "system", "README.md", "Allrun"}:
            continue
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()
    for subdir in [case_dir / "constant" / "polyMesh", case_dir / "constant" / "extendedFeatureEdgeMesh"]:
        if subdir.exists():
            shutil.rmtree(subdir)


def run_openfoam_case(case_dir: Path, timeout_s: int) -> None:
    clean_openfoam_runtime(case_dir)
    case_wsl = shlex.quote(wsl_path(case_dir))
    script = (
        "set -eo pipefail; "
        "if [ -f /opt/openfoam13/etc/bashrc ]; then source /opt/openfoam13/etc/bashrc >/dev/null 2>&1; fi; "
        f"cd {case_wsl}; "
        "surfaceFeatures > log.surfaceFeatures 2>&1; "
        "blockMesh > log.blockMesh 2>&1; "
        "snappyHexMesh -overwrite > log.snappyHexMesh 2>&1; "
        "checkMesh > log.checkMesh 2>&1; "
        "foamRun -solver incompressibleFluid > log.foamRun 2>&1"
    )
    subprocess.run(["wsl", "-e", "bash", "-lc", script], check=True, timeout=timeout_s)


def parse_cells(log_path: Path) -> int | None:
    if not log_path.exists():
        return None
    import re

    text = log_path.read_text(encoding="utf-8", errors="replace")
    matches = re.findall(r"^\s*cells:\s+(\d+)", text, flags=re.MULTILINE)
    if not matches:
        matches = re.findall(r"^\s*nCells:\s+(\d+)", text, flags=re.MULTILINE)
    return int(matches[-1]) if matches else None


def parse_wall_patch_faces(log_path: Path) -> int | None:
    if not log_path.exists():
        return None
    import re

    text = log_path.read_text(encoding="utf-8", errors="replace")
    matches = re.findall(r"^\s*needletail_wall\s+(\d+)\s+\d+", text, flags=re.MULTILINE)
    return int(matches[-1]) if matches else None


def prepare_candidate_config(
    *,
    base_cfg: dict[str, Any],
    search_space: SearchSpace,
    parameters: dict[str, float],
    output_dir: Path,
    project_root: Path,
    mesh_cfg: dict[str, Any],
    operating_point: dict[str, Any],
    trial_note: str,
) -> dict[str, Any]:
    cfg = search_space.apply(base_cfg, parameters)
    cfg["quality"] = mesh_cfg.get("quality", cfg.get("quality", "cfd"))
    cfg["output_dir"] = relative_to_project(output_dir, project_root)

    openfoam = cfg.setdefault("openfoam", {})
    openfoam["enabled"] = True
    openfoam.update(deepcopy(mesh_cfg.get("openfoam", {})))
    openfoam["freestream_speed_mps"] = float(operating_point.get("freestream_speed_mps", openfoam.get("freestream_speed_mps", 20.0)))
    openfoam["reference_area_m2"] = float(operating_point.get("reference_area_m2", openfoam.get("reference_area_m2", 0.015)))
    openfoam["tri_surface_dir"] = relative_to_project(output_dir / "openfoam" / "constant" / "triSurface", project_root)
    openfoam["optimization_note"] = trial_note
    return cfg


def evaluate_candidate(
    *,
    project_root: Path,
    study_root: Path,
    trial_dir: Path,
    trial_number: int,
    candidate_hash: str,
    base_cfg: dict[str, Any],
    search_space: SearchSpace,
    parameters: dict[str, float],
    normalized_parameters: dict[str, float],
    mesh_cfg: dict[str, Any],
    operating_point: dict[str, Any],
    constraints: ConstraintSet,
    timeout_s: int,
    skip_openfoam: bool,
) -> TrialResult:
    started = utc_now()
    assert_under(trial_dir, study_root)
    if trial_dir.exists():
        shutil.rmtree(trial_dir)
    trial_dir.mkdir(parents=True)

    config_path = trial_dir / "config.yaml"
    case_dir = trial_dir / "openfoam"
    paths = {
        "trial_dir": relative_to_project(trial_dir, project_root),
        "config": relative_to_project(config_path, project_root),
        "case_dir": relative_to_project(case_dir, project_root),
    }
    objective_name = str(operating_point.get("objective", "aerodynamic_power"))

    try:
        cfg = prepare_candidate_config(
            base_cfg=base_cfg,
            search_space=search_space,
            parameters=parameters,
            output_dir=trial_dir,
            project_root=project_root,
            mesh_cfg=mesh_cfg,
            operating_point=operating_point,
            trial_note=f"optimization trial {trial_number} {candidate_hash[:12]}",
        )
        config_path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
        (trial_dir / "parameters.json").write_text(
            json.dumps(
                {
                    "candidate_hash": candidate_hash,
                    "parameters": parameters,
                    "normalized_parameters": normalized_parameters,
                    "mesh": mesh_cfg,
                    "operating_point": operating_point,
                },
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )

        generator = NeedleTailGenerator(config_path)
        generator.run()

        geometry_validation = constraints.validate_geometry(cfg, trial_dir)
        (trial_dir / "geometry_validation.json").write_text(json.dumps(geometry_validation, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        constraint_values = list(geometry_validation["constraint_values"])
        violations = list(geometry_validation["violations"])
        metrics: dict[str, Any] = {"geometry_validation": geometry_validation}

        if violations:
            result = TrialResult(
                trial_number=trial_number,
                candidate_hash=candidate_hash,
                status=GEOMETRY_INVALID,
                objective_name=objective_name,
                objective=None,
                penalty_objective=infeasible_penalty(constraint_values),
                parameters=parameters,
                normalized_parameters=normalized_parameters,
                constraint_values=constraint_values,
                violations=violations,
                metrics=metrics,
                paths=paths,
                started_at=started,
                finished_at=utc_now(),
            )
            write_trial_result(trial_dir / "trial_result.json", result)
            return result

        if skip_openfoam:
            geometry_report = json.loads((trial_dir / "metadata" / "geometry_report.json").read_text(encoding="utf-8"))
            proxy = geometry_proxy_objective(geometry_report, float(cfg["openfoam"].get("freestream_speed_mps", 20.0)))
            metrics.update(proxy)
            proxy_objective = float(proxy["geometry_proxy_area_speed_cubed"])
            result = TrialResult(
                trial_number=trial_number,
                candidate_hash=candidate_hash,
                status=GEOMETRY_ONLY,
                objective_name=str(proxy["objective_name"]),
                objective=proxy_objective,
                penalty_objective=proxy_objective,
                parameters=parameters,
                normalized_parameters=normalized_parameters,
                constraint_values=constraint_values,
                violations=[],
                metrics=metrics,
                paths=paths,
                started_at=started,
                finished_at=utc_now(),
            )
            write_trial_result(trial_dir / "trial_result.json", result)
            return result

        try:
            run_openfoam_case(case_dir, timeout_s)
        except Exception as exc:  # noqa: BLE001
            result = TrialResult(
                trial_number=trial_number,
                candidate_hash=candidate_hash,
                status=MESH_FAILED if not (case_dir / "log.checkMesh").exists() else SOLVER_FAILED,
                objective_name=objective_name,
                objective=None,
                penalty_objective=infeasible_penalty(constraint_values),
                parameters=parameters,
                normalized_parameters=normalized_parameters,
                constraint_values=constraint_values,
                violations=violations,
                metrics=metrics,
                paths=paths,
                error=f"{type(exc).__name__}: {exc}",
                started_at=started,
                finished_at=utc_now(),
            )
            write_trial_result(trial_dir / "trial_result.json", result)
            return result

        cells = parse_cells(case_dir / "log.checkMesh")
        wall_patch_faces = parse_wall_patch_faces(case_dir / "log.checkMesh")
        mesh_validation = constraints.validate_openfoam_mesh(cells, wall_patch_faces)
        constraint_values.extend(mesh_validation["constraint_values"])
        violations.extend(mesh_validation["violations"])
        metrics["cells"] = cells
        metrics["wall_patch_faces"] = wall_patch_faces
        metrics["mesh_validation"] = mesh_validation

        objective_metrics = evaluate_aerodynamic_power(case_dir, cfg, constraints.convergence)
        metrics.update(objective_metrics)
        convergence = check_force_convergence(metrics, constraints.convergence)
        constraint_values.extend(convergence["constraint_values"])
        violations.extend(convergence["violations"])
        metrics["convergence"] = convergence

        objective = float(metrics["aerodynamic_power_w"])
        status = FEASIBLE if not violations and convergence["converged"] else NOT_CONVERGED
        result = TrialResult(
            trial_number=trial_number,
            candidate_hash=candidate_hash,
            status=status,
            objective_name="aerodynamic_power_w",
            objective=objective,
            penalty_objective=objective if status == FEASIBLE else infeasible_penalty(constraint_values),
            parameters=parameters,
            normalized_parameters=normalized_parameters,
            constraint_values=constraint_values,
            violations=violations,
            metrics=metrics,
            paths=paths,
            started_at=started,
            finished_at=utc_now(),
        )
        write_trial_result(trial_dir / "trial_result.json", result)
        return result
    except Exception as exc:  # noqa: BLE001
        result = TrialResult(
            trial_number=trial_number,
            candidate_hash=candidate_hash,
            status=SOLVER_FAILED,
            objective_name=objective_name,
            objective=None,
            penalty_objective=1.0e12,
            parameters=parameters,
            normalized_parameters=normalized_parameters,
            constraint_values=[],
            violations=[],
            metrics={},
            paths=paths,
            error=f"{type(exc).__name__}: {exc}",
            started_at=started,
            finished_at=utc_now(),
        )
        write_trial_result(trial_dir / "trial_result.json", result)
        return result
