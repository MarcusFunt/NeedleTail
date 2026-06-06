from __future__ import annotations

import math
import statistics
from pathlib import Path
from typing import Any


AIR_DENSITY_KG_M3 = 1.225


def parse_force_coeff_rows(path: Path) -> list[dict[str, float]]:
    rows: list[dict[str, float]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 6:
            continue
        rows.append(
            {
                "time": float(parts[0]),
                "cm": float(parts[1]),
                "cd": float(parts[2]),
                "cl": float(parts[3]),
                "cl_front": float(parts[4]),
                "cl_rear": float(parts[5]),
            }
        )
    if not rows:
        raise RuntimeError(f"No force coefficient rows found in {path}")
    return rows


def summarize_force_coeffs(path: Path, tail_fraction: float = 0.35) -> dict[str, float | int]:
    rows = parse_force_coeff_rows(path)
    tail_count = max(1, int(math.ceil(len(rows) * tail_fraction)))
    tail = rows[-tail_count:]
    result: dict[str, float | int] = {
        "force_rows": len(rows),
        "tail_rows": len(tail),
        "time_final": rows[-1]["time"],
    }
    for key in ["cm", "cd", "cl", "cl_front", "cl_rear"]:
        values = [row[key] for row in tail]
        result[f"{key}_final"] = rows[-1][key]
        result[f"{key}_tail_mean"] = sum(values) / len(values)
        result[f"{key}_tail_std"] = statistics.pstdev(values) if len(values) > 1 else 0.0
    return result


def drag_newtons(cd: float, speed_mps: float, reference_area_m2: float) -> float:
    return 0.5 * AIR_DENSITY_KG_M3 * speed_mps * speed_mps * reference_area_m2 * cd


def aerodynamic_power_w(drag_n: float, speed_mps: float) -> float:
    return drag_n * speed_mps


def evaluate_aerodynamic_power(case_dir: Path, cfg: dict[str, Any], convergence_cfg: dict[str, Any]) -> dict[str, Any]:
    force_path = case_dir / "postProcessing" / "forceCoeffs" / "0" / "forceCoeffs.dat"
    metrics = dict(summarize_force_coeffs(force_path, tail_fraction=float(convergence_cfg.get("tail_fraction", 0.35))))
    speed = float(cfg["openfoam"].get("freestream_speed_mps", 20.0))
    reference_area = float(cfg["openfoam"].get("reference_area_m2", 0.015))
    cd_tail_mean = float(metrics["cd_tail_mean"])
    drag = drag_newtons(cd_tail_mean, speed, reference_area)
    metrics["drag_n_tail_mean"] = drag
    metrics["aerodynamic_power_w"] = aerodynamic_power_w(drag, speed)
    metrics["objective_name"] = "aerodynamic_power_w"
    return metrics


def geometry_proxy_objective(geometry_report: dict[str, Any], speed_mps: float) -> dict[str, Any]:
    wall_stats = geometry_report.get("openfoam", {}).get("wall_stats_meters", {})
    wall_area = wall_stats.get("area_mm2")
    if wall_area is None:
        bounds = geometry_report.get("bounds", {}).get("cfd_clean", {}).get("size", [0.0, 0.0, 0.0])
        wall_area = float(bounds[1]) * float(bounds[2]) * 1.0e-6
    objective = float(wall_area) * speed_mps**3
    return {
        "objective_name": "geometry_proxy_area_speed_cubed",
        "wall_area_proxy_m2": float(wall_area),
        "geometry_proxy_area_speed_cubed": objective,
    }


def infeasible_penalty(constraint_values: list[float], base: float = 1.0e9) -> float:
    positive = [max(0.0, float(value)) for value in constraint_values]
    return base + sum(value * value for value in positive)
