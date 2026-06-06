from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path
from typing import Any

from .candidate import FEASIBLE, GEOMETRY_ONLY, TrialResult


def write_manifest(study_root: Path, payload: dict[str, Any]) -> None:
    study_root.mkdir(parents=True, exist_ok=True)
    (study_root / "study_manifest.json").write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def collect_results(study_root: Path) -> list[TrialResult]:
    results = []
    for path in sorted(study_root.glob("trial_*/trial_result.json")):
        try:
            results.append(TrialResult.from_dict(json.loads(path.read_text(encoding="utf-8"))))
        except (OSError, TypeError, json.JSONDecodeError):
            continue
    return sorted(results, key=lambda item: item.trial_number)


def best_result(results: list[TrialResult], include_geometry_only: bool = False) -> TrialResult | None:
    allowed = {FEASIBLE}
    if include_geometry_only:
        allowed.add(GEOMETRY_ONLY)
    candidates = [result for result in results if result.status in allowed and result.objective is not None]
    if not candidates:
        return None
    return min(candidates, key=lambda item: float(item.objective))


def write_best_snapshot(study_root: Path, result: TrialResult) -> None:
    source_dir = study_root / result.paths["trial_dir"].split("/")[-1]
    best_dir = study_root / "best" / f"trial_{result.trial_number:04d}_{result.candidate_hash[:12]}"
    best_dir.mkdir(parents=True, exist_ok=True)
    for name in ["config.yaml", "parameters.json", "trial_result.json", "geometry_validation.json"]:
        src = source_dir / name
        if src.exists():
            shutil.copy2(src, best_dir / name)
    (study_root / "best" / "current_best.json").write_text(json.dumps(result.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")


def write_summary(study_root: Path, results: list[TrialResult], include_geometry_only: bool = False) -> None:
    payload = [result.to_dict() for result in results]
    (study_root / "summary.json").write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    fieldnames = [
        "trial_number",
        "candidate_hash",
        "status",
        "objective_name",
        "objective",
        "penalty_objective",
        "aerodynamic_power_w",
        "drag_n_tail_mean",
        "cd_tail_mean",
        "cl_tail_mean",
        "cm_tail_mean",
        "cells",
        "wall_patch_faces",
        "violations",
        "trial_dir",
    ]
    with (study_root / "summary.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for result in results:
            row = {
                "trial_number": result.trial_number,
                "candidate_hash": result.candidate_hash,
                "status": result.status,
                "objective_name": result.objective_name,
                "objective": result.objective,
                "penalty_objective": result.penalty_objective,
                "aerodynamic_power_w": result.metrics.get("aerodynamic_power_w"),
                "drag_n_tail_mean": result.metrics.get("drag_n_tail_mean"),
                "cd_tail_mean": result.metrics.get("cd_tail_mean"),
                "cl_tail_mean": result.metrics.get("cl_tail_mean"),
                "cm_tail_mean": result.metrics.get("cm_tail_mean"),
                "cells": result.metrics.get("cells"),
                "wall_patch_faces": result.metrics.get("wall_patch_faces"),
                "violations": "; ".join(item.get("name", "") for item in result.violations),
                "trial_dir": result.paths.get("trial_dir"),
            }
            writer.writerow(row)

    best = best_result(results, include_geometry_only=include_geometry_only)
    if best:
        write_best_snapshot(study_root, best)

    lines = [
        "# NeedleTail CFD optimization study",
        "",
        "| Trial | Status | Objective | Cd | Drag N | Cells | Violations |",
        "| ---: | --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for result in results:
        violations = ", ".join(item.get("name", "") for item in result.violations)
        lines.append(
            "| {trial} | {status} | {objective} | {cd} | {drag} | {cells} | {violations} |".format(
                trial=result.trial_number,
                status=result.status,
                objective=format_float(result.objective),
                cd=format_float(result.metrics.get("cd_tail_mean")),
                drag=format_float(result.metrics.get("drag_n_tail_mean")),
                cells=result.metrics.get("cells") or "",
                violations=violations,
            )
        )
    if best:
        lines.extend(
            [
                "",
                "## Current best",
                "",
                f"- Trial: {best.trial_number}",
                f"- Objective: {format_float(best.objective)} ({best.objective_name})",
                f"- Candidate hash: `{best.candidate_hash}`",
            ]
        )
    (study_root / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def format_float(value: Any) -> str:
    if value is None or value == "":
        return ""
    return f"{float(value):.6g}"


def stagnated(results: list[TrialResult], min_feasible: int, window: int, min_improvement_fraction: float) -> bool:
    feasible = [result for result in results if result.status == FEASIBLE and result.objective is not None]
    if len(feasible) < min_feasible or len(feasible) <= window:
        return False
    historical_best = min(float(result.objective) for result in feasible[:-window])
    recent_best = min(float(result.objective) for result in feasible[-window:])
    if historical_best <= 0:
        return False
    improvement = (historical_best - recent_best) / historical_best
    return improvement < min_improvement_fraction
