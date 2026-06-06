from __future__ import annotations

import argparse
import csv
from copy import deepcopy
import json
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from needletail.generator import NeedleTailGenerator


AIR_DENSITY_KG_M3 = 1.225

VariantMutator = Callable[[dict[str, Any]], None]


def scale_fuselage(cfg: dict[str, Any], width_scale: float, height_scale: float) -> None:
    fuselage = cfg["fuselage"]
    fuselage["max_width_mm"] = round(float(fuselage["max_width_mm"]) * width_scale, 4)
    fuselage["max_height_mm"] = round(float(fuselage["max_height_mm"]) * height_scale, 4)
    fuselage["nose_tip_diameter_mm"] = round(float(fuselage["nose_tip_diameter_mm"]) * min(width_scale, height_scale), 4)
    fuselage["tail_cutoff_diameter_mm"] = round(float(fuselage["tail_cutoff_diameter_mm"]) * min(width_scale, height_scale), 4)
    for station in fuselage.get("explicit_stations", []):
        station["width_mm"] = round(float(station["width_mm"]) * width_scale, 4)
        station["height_mm"] = round(float(station["height_mm"]) * height_scale, 4)


def add_motor_front_fairings(cfg: dict[str, Any]) -> None:
    motor = cfg["motor"]
    motor["front_fairing_enabled"] = True
    motor["front_fairing_length_mm"] = 7.1
    motor["front_fairing_tip_diameter_mm"] = 4.8
    motor["front_fairing_profile_power"] = 0.82
    motor["front_fairing_stations"] = 9


def slim_fuselage_and_nose(cfg: dict[str, Any]) -> None:
    scale_fuselage(cfg, width_scale=0.94, height_scale=0.92)
    fuselage = cfg["fuselage"]
    fuselage["max_section_fraction_from_tail"] = 0.68
    fuselage["nose_power"] = 1.72
    fuselage["tail_power"] = 1.45
    fuselage["superellipse_exponent"] = 2.08


def trim_arms_and_pods(cfg: dict[str, Any]) -> None:
    wing = cfg["wings"]["horizontal_wing"]
    wing["root_chord_mm"] = 80.0
    wing["tip_chord_mm"] = 52.0
    wing["sweep_tip_mm"] = 20.0
    wing["twist_tip_deg"] = -0.35
    wing["thickness_scale"] = 0.88
    for station in wing["stations"]:
        station["chord_factor"] = round(float(station.get("chord_factor", 1.0)) * 0.96, 4)
        station["thickness_factor"] = round(max(0.52, float(station.get("thickness_factor", 1.0)) * 0.86), 4)

    pods = cfg["pods"]
    pods["center_x_mm"] = -4.0
    pods["length_mm"] = 126.0
    pods["max_diameter_mm"] = 24.2
    pods["nose_diameter_mm"] = 19.0
    pods["tail_diameter_mm"] = 2.7
    pods["max_diameter_fraction_from_tail"] = 0.64
    pods["wing_blend_length_mm"] = 20.0


VARIANTS: list[tuple[str, str, list[VariantMutator]]] = [
    (
        "iter00_baseline",
        "Original NeedleTail geometry with exposed motor-front caps.",
        [],
    ),
    (
        "iter01_motor_fairings",
        "Added short spinner-like fairings ahead of all four motor bell faces.",
        [add_motor_front_fairings],
    ),
    (
        "iter02_slim_fuselage",
        "Kept the motor fairings and slimmed the fuselage cross-section with a longer nose taper.",
        [add_motor_front_fairings, slim_fuselage_and_nose],
    ),
    (
        "iter03_trimmed_arms_pods",
        "Kept the slimmer fuselage, then reduced arm thickness/chord and reshaped pods into longer motor cowlings.",
        [add_motor_front_fairings, slim_fuselage_and_nose, trim_arms_and_pods],
    ),
]


def wsl_path(path: Path) -> str:
    resolved = path.resolve()
    drive = resolved.drive.rstrip(":").lower()
    if not drive:
        return resolved.as_posix()
    relative = resolved.relative_to(resolved.anchor).as_posix()
    return f"/mnt/{drive}/{relative}"


def write_variant_config(base_cfg: dict[str, Any], out_dir: Path, variant_name: str, mutators: list[VariantMutator]) -> Path:
    cfg = deepcopy(base_cfg)
    for mutator in mutators:
        mutator(cfg)

    cfg["quality"] = "preview"
    cfg["output_dir"] = str(out_dir.relative_to(PROJECT_ROOT)).replace("\\", "/")
    cfg["openfoam"]["base_cell_size_m"] = 0.075
    cfg["openfoam"]["surface_refinement_min"] = 1
    cfg["openfoam"]["surface_refinement_max"] = 2
    cfg["openfoam"]["feature_refinement_level"] = 1
    cfg["openfoam"]["cells_between_levels"] = 2
    cfg["openfoam"]["upstream_lengths"] = 3.0
    cfg["openfoam"]["downstream_lengths"] = 5.0
    cfg["openfoam"]["side_lengths"] = 3.5
    cfg["openfoam"]["end_time"] = 28
    cfg["openfoam"]["write_interval"] = 28
    cfg["openfoam"]["tri_surface_dir"] = str((out_dir / "openfoam" / "constant" / "triSurface").relative_to(PROJECT_ROOT)).replace("\\", "/")
    cfg["openfoam"]["iteration_note"] = variant_name

    config_path = out_dir / "config.yaml"
    config_path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    return config_path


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


def run_openfoam(case_dir: Path, timeout_s: int) -> None:
    clean_openfoam_runtime(case_dir)
    case_wsl = shlex.quote(wsl_path(case_dir))
    script = (
        "set -euo pipefail; "
        f"cd {case_wsl}; "
        "surfaceFeatures > log.surfaceFeatures 2>&1; "
        "blockMesh > log.blockMesh 2>&1; "
        "snappyHexMesh -overwrite > log.snappyHexMesh 2>&1; "
        "checkMesh > log.checkMesh 2>&1; "
        "foamRun -solver incompressibleFluid > log.foamRun 2>&1"
    )
    subprocess.run(["wsl", "-e", "bash", "-lc", script], check=True, timeout=timeout_s)


def parse_force_coeffs(path: Path) -> dict[str, float | int]:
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

    tail = rows[max(0, int(len(rows) * 0.65)) :]
    result: dict[str, float | int] = {"force_rows": len(rows)}
    for key in ["cm", "cd", "cl", "cl_front", "cl_rear"]:
        result[f"{key}_final"] = rows[-1][key]
        result[f"{key}_tail_mean"] = sum(row[key] for row in tail) / len(tail)
    result["time_final"] = rows[-1]["time"]
    return result


def parse_cells(log_path: Path) -> int | None:
    if not log_path.exists():
        return None
    text = log_path.read_text(encoding="utf-8", errors="replace")
    matches = re.findall(r"^\s*cells:\s+(\d+)", text, flags=re.MULTILINE)
    if not matches:
        matches = re.findall(r"^\s*nCells:\s+(\d+)", text, flags=re.MULTILINE)
    return int(matches[-1]) if matches else None


def parse_wall_patch_faces(log_path: Path) -> int | None:
    if not log_path.exists():
        return None
    text = log_path.read_text(encoding="utf-8", errors="replace")
    matches = re.findall(r"^\s*needletail_wall\s+(\d+)\s+\d+", text, flags=re.MULTILINE)
    return int(matches[-1]) if matches else None


def screening_warning(cells: int | None, wall_patch_faces: int | None) -> str:
    warnings = []
    if cells is None or cells < 100_000:
        warnings.append("screening mesh: low cell count")
    if wall_patch_faces is None or wall_patch_faces < 5_000:
        warnings.append("screening mesh: low wall-patch face count")
    return "; ".join(warnings)


def variant_geometry_stats(out_dir: Path) -> dict[str, Any]:
    report_path = out_dir / "metadata" / "geometry_report.json"
    if not report_path.exists():
        return {}
    report = json.loads(report_path.read_text(encoding="utf-8"))
    wall_stats = report.get("openfoam", {}).get("wall_stats_meters", {})
    return {
        "wall_area_m2": wall_stats.get("area_mm2"),
        "wall_volume_m3": wall_stats.get("volume_mm3"),
        "wall_faces": wall_stats.get("faces"),
        "bounds_m": wall_stats.get("bounds"),
    }


def write_summary(out_root: Path, rows: list[dict[str, Any]]) -> None:
    summary_json = out_root / "summary.json"
    summary_csv = out_root / "summary.csv"
    report_md = out_root / "report.md"
    summary_json.write_text(json.dumps(rows, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    fieldnames = [
        "iteration",
        "name",
        "status",
        "cd_final",
        "cd_tail_mean",
        "drag_n_tail_mean",
        "cl_final",
        "cl_tail_mean",
        "cm_final",
        "cm_tail_mean",
        "force_rows",
        "cells",
        "wall_patch_faces",
        "wall_area_m2",
        "quality_warning",
        "note",
        "case_dir",
    ]
    with summary_csv.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in fieldnames})

    successful = [row for row in rows if row.get("status") == "ok"]
    lines = [
        "# NeedleTail CFD design loop",
        "",
        "Coarse OpenFOAM 13 external-flow screening comparison at 20 m/s. These runs are useful only for catching large geometry regressions and choosing candidates for a proper validation run; do not treat the drag deltas as validated aerodynamic performance.",
        "",
        "| Iteration | Variant | Cd tail mean | Drag N | Cl tail mean | Cells | Wall patch faces | Quality warning | Note |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | --- | --- |",
    ]
    for row in rows:
        lines.append(
            "| {iteration} | {name} | {cd:.5f} | {drag:.3f} | {cl:.5f} | {cells} | {wall_patch_faces} | {quality_warning} | {note} |".format(
                iteration=row.get("iteration", ""),
                name=row.get("name", ""),
                cd=float(row.get("cd_tail_mean", 0.0)),
                drag=float(row.get("drag_n_tail_mean", 0.0)),
                cl=float(row.get("cl_tail_mean", 0.0)),
                cells=row.get("cells", ""),
                wall_patch_faces=row.get("wall_patch_faces", ""),
                quality_warning=row.get("quality_warning", ""),
                note=row.get("note", ""),
            )
        )
    if len(successful) >= 2:
        first = successful[0]
        last = successful[-1]
        cd_improvement = (float(first["cd_tail_mean"]) - float(last["cd_tail_mean"])) / float(first["cd_tail_mean"]) * 100.0
        drag_improvement = (float(first["drag_n_tail_mean"]) - float(last["drag_n_tail_mean"])) / float(first["drag_n_tail_mean"]) * 100.0
        lines.extend(
            [
                "",
                "## First-to-last comparison",
                "",
                f"- Cd tail mean: {first['cd_tail_mean']:.6f} -> {last['cd_tail_mean']:.6f} ({cd_improvement:.2f}% lower).",
                f"- Drag at 20 m/s: {first['drag_n_tail_mean']:.4f} N -> {last['drag_n_tail_mean']:.4f} N ({drag_improvement:.2f}% lower).",
            ]
        )
    report_md.write_text("\n".join(lines) + "\n", encoding="utf-8")


def run_loop(base_config: Path, out_root: Path, timeout_s: int, skip_openfoam: bool) -> list[dict[str, Any]]:
    base_cfg = yaml.safe_load(base_config.read_text(encoding="utf-8"))
    out_root.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []
    for idx, (name, note, mutators) in enumerate(VARIANTS):
        out_dir = out_root / name
        if out_dir.exists():
            shutil.rmtree(out_dir)
        out_dir.mkdir(parents=True)
        config_path = write_variant_config(base_cfg, out_dir, name, mutators)
        generator = NeedleTailGenerator(config_path)
        generator.run()
        case_dir = out_dir / "openfoam"

        row: dict[str, Any] = {
            "iteration": idx,
            "name": name,
            "note": note,
            "config": str(config_path.relative_to(PROJECT_ROOT)).replace("\\", "/"),
            "case_dir": str(case_dir.relative_to(PROJECT_ROOT)).replace("\\", "/"),
        }
        row.update(variant_geometry_stats(out_dir))

        try:
            if not skip_openfoam:
                run_openfoam(case_dir, timeout_s)
            coeffs = parse_force_coeffs(case_dir / "postProcessing" / "forceCoeffs" / "0" / "forceCoeffs.dat")
            row.update(coeffs)
            speed = float(base_cfg["openfoam"].get("freestream_speed_mps", 20.0))
            ref_area = float(base_cfg["openfoam"].get("reference_area_m2", 0.015))
            dynamic_pressure = 0.5 * AIR_DENSITY_KG_M3 * speed * speed
            row["drag_n_final"] = dynamic_pressure * ref_area * float(row["cd_final"])
            row["drag_n_tail_mean"] = dynamic_pressure * ref_area * float(row["cd_tail_mean"])
            row["cells"] = parse_cells(case_dir / "log.checkMesh")
            row["wall_patch_faces"] = parse_wall_patch_faces(case_dir / "log.checkMesh")
            row["quality_warning"] = screening_warning(row.get("cells"), row.get("wall_patch_faces"))
            row["status"] = "ok"
        except Exception as exc:  # noqa: BLE001
            row["status"] = "failed"
            row["error"] = f"{type(exc).__name__}: {exc}"
        rows.append(row)
        write_summary(out_root, rows)
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run coarse OpenFOAM design-loop comparisons for NeedleTail.")
    parser.add_argument("--config", default="config/needletail.yaml", help="Base NeedleTail YAML config.")
    parser.add_argument("--output-root", default="generated/cfd_iterations", help="Directory for iteration artifacts.")
    parser.add_argument("--timeout-s", type=int, default=1800, help="Timeout for each OpenFOAM run.")
    parser.add_argument("--skip-openfoam", action="store_true", help="Generate geometry/configs only; parse existing force data if present.")
    args = parser.parse_args(argv)

    rows = run_loop(
        PROJECT_ROOT / args.config,
        PROJECT_ROOT / args.output_root,
        timeout_s=args.timeout_s,
        skip_openfoam=args.skip_openfoam,
    )
    successful = [row for row in rows if row.get("status") == "ok"]
    print(f"Wrote CFD loop artifacts under {args.output_root}")
    if successful:
        print(f"Best Cd tail mean: {min(float(row['cd_tail_mean']) for row in successful):.6f}")
    return 0 if len(successful) == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
