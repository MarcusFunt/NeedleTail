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
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from needletail.generator import NeedleTailGenerator
from scripts.cfd_design_loop import AIR_DENSITY_KG_M3, parse_cells, parse_force_coeffs, parse_wall_patch_faces, wsl_path
from scripts.export_openfoam_visualizations import export_visualizations


VALIDATION_ROOT = PROJECT_ROOT / "generated" / "cfd_validation"


CASE_SOURCES = {
    "baseline": PROJECT_ROOT / "generated" / "cfd_iterations" / "iter00_baseline" / "config.yaml",
    "final": PROJECT_ROOT / "config" / "needletail.yaml",
}


def assert_validation_path(path: Path) -> None:
    resolved = path.resolve()
    root = VALIDATION_ROOT.resolve()
    if not resolved.is_relative_to(root):
        raise ValueError(f"Refusing to delete outside validation root: {resolved}")


def prepare_config(source_config: Path, output_dir: Path, end_time: int, write_interval: int) -> Path:
    cfg = yaml.safe_load(source_config.read_text(encoding="utf-8"))
    cfg = deepcopy(cfg)
    cfg["quality"] = "cfd"
    cfg["output_dir"] = str(output_dir.relative_to(PROJECT_ROOT)).replace("\\", "/")

    openfoam = cfg.setdefault("openfoam", {})
    openfoam["enabled"] = True
    openfoam["base_cell_size_m"] = 0.04
    openfoam["surface_refinement_min"] = 3
    openfoam["surface_refinement_max"] = 4
    openfoam["feature_refinement_level"] = 3
    openfoam["cells_between_levels"] = 3
    openfoam["upstream_lengths"] = 4.0
    openfoam["downstream_lengths"] = 8.0
    openfoam["side_lengths"] = 5.0
    openfoam["end_time"] = int(end_time)
    openfoam["write_interval"] = int(write_interval)
    openfoam["tri_surface_dir"] = str((output_dir / "openfoam" / "constant" / "triSurface").relative_to(PROJECT_ROOT)).replace("\\", "/")
    openfoam["validation_note"] = "CFD-resolution validation mesh. No prism boundary-layer stack is generated yet."

    config_path = output_dir / "config.yaml"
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


def run_openfoam_validation(case_dir: Path, timeout_s: int) -> None:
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
        "foamRun -solver incompressibleFluid > log.foamRun 2>&1; "
        "foamToVTK -latestTime -nearCellValue -fields '(p U)' -useTimeName > log.foamToVTK 2>&1"
    )
    subprocess.run(["wsl", "-e", "bash", "-lc", script], check=True, timeout=timeout_s)


def parse_final_solver_residuals(log_path: Path) -> dict[str, float]:
    if not log_path.exists():
        return {}
    text = log_path.read_text(encoding="utf-8", errors="replace")
    result: dict[str, float] = {}
    for field in ["Ux", "Uy", "Uz", "p", "k", "omega"]:
        matches = re.findall(rf"Solving for {field}, Initial residual = ([0-9.eE+-]+), Final residual = ([0-9.eE+-]+)", text)
        if matches:
            result[f"{field}_initial_residual_last"] = float(matches[-1][0])
            result[f"{field}_final_residual_last"] = float(matches[-1][1])
    time_matches = re.findall(r"^Time = ([0-9.eE+-]+)s?$", text, flags=re.MULTILINE)
    if time_matches:
        result["solver_time_last"] = float(time_matches[-1])
    return result


def mesh_quality_note(cells: int | None, wall_patch_faces: int | None) -> str:
    notes = []
    if cells is None or cells < 500_000:
        notes.append("below 500k cells")
    if wall_patch_faces is None or wall_patch_faces < 10_000:
        notes.append("below 10k wall-patch faces")
    notes.append("no prism boundary-layer stack")
    return "; ".join(notes)


def drag_newtons(cd: float, speed: float, area: float) -> float:
    return 0.5 * AIR_DENSITY_KG_M3 * speed * speed * area * cd


def write_summary(rows: list[dict[str, Any]]) -> None:
    VALIDATION_ROOT.mkdir(parents=True, exist_ok=True)
    (VALIDATION_ROOT / "summary.json").write_text(json.dumps(rows, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    fieldnames = [
        "case",
        "status",
        "cd_tail_mean",
        "drag_n_tail_mean",
        "cl_tail_mean",
        "cm_tail_mean",
        "force_rows",
        "time_final",
        "cells",
        "wall_patch_faces",
        "mesh_note",
        "case_dir",
    ]
    with (VALIDATION_ROOT / "summary.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in fieldnames})

    lines = [
        "# NeedleTail CFD validation runs",
        "",
        "These are CFD-resolution checks intended to replace the earlier 36k-cell screening visuals. They still are not final certification-grade CFD because the mesh currently has no prism boundary-layer stack or mesh-independence sweep.",
        "",
        "| Case | Cd tail mean | Drag N | Cl tail mean | Cells | Wall patch faces | Mesh note |",
        "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for row in rows:
        if row.get("status") != "ok":
            lines.append(f"| {row.get('case', '')} | failed |  |  |  |  | {row.get('error', '')} |")
            continue
        lines.append(
            "| {case} | {cd:.6f} | {drag:.4f} | {cl:.6f} | {cells} | {wall_patch_faces} | {mesh_note} |".format(
                case=row.get("case", ""),
                cd=float(row.get("cd_tail_mean", 0.0)),
                drag=float(row.get("drag_n_tail_mean", 0.0)),
                cl=float(row.get("cl_tail_mean", 0.0)),
                cells=row.get("cells", ""),
                wall_patch_faces=row.get("wall_patch_faces", ""),
                mesh_note=row.get("mesh_note", ""),
            )
        )
    successful = [row for row in rows if row.get("status") == "ok"]
    if len(successful) >= 2:
        first = successful[0]
        last = successful[-1]
        cd_delta = (float(first["cd_tail_mean"]) - float(last["cd_tail_mean"])) / float(first["cd_tail_mean"]) * 100.0
        lines.extend(
            [
                "",
                "## Comparison",
                "",
                f"- Cd tail mean: {first['case']} {first['cd_tail_mean']:.6f} -> {last['case']} {last['cd_tail_mean']:.6f} ({cd_delta:.2f}% lower).",
            ]
        )
    (VALIDATION_ROOT / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def run_case(case_name: str, end_time: int, write_interval: int, timeout_s: int, skip_openfoam: bool) -> dict[str, Any]:
    source = CASE_SOURCES[case_name]
    output_dir = VALIDATION_ROOT / case_name
    assert_validation_path(output_dir)
    if output_dir.exists() and not skip_openfoam:
        shutil.rmtree(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    if not skip_openfoam:
        config_path = prepare_config(source, output_dir, end_time, write_interval)
        generator = NeedleTailGenerator(config_path)
        generator.run()
        run_openfoam_validation(output_dir / "openfoam", timeout_s)

    case_dir = output_dir / "openfoam"
    row: dict[str, Any] = {
        "case": case_name,
        "case_dir": str(case_dir.relative_to(PROJECT_ROOT)).replace("\\", "/"),
    }
    try:
        coeffs = parse_force_coeffs(case_dir / "postProcessing" / "forceCoeffs" / "0" / "forceCoeffs.dat")
        row.update(coeffs)
        cfg = yaml.safe_load((output_dir / "config.yaml").read_text(encoding="utf-8"))
        speed = float(cfg["openfoam"].get("freestream_speed_mps", 20.0))
        area = float(cfg["openfoam"].get("reference_area_m2", 0.015))
        row["drag_n_tail_mean"] = drag_newtons(float(row["cd_tail_mean"]), speed, area)
        row["drag_n_final"] = drag_newtons(float(row["cd_final"]), speed, area)
        row["cells"] = parse_cells(case_dir / "log.checkMesh")
        row["wall_patch_faces"] = parse_wall_patch_faces(case_dir / "log.checkMesh")
        row["mesh_note"] = mesh_quality_note(row.get("cells"), row.get("wall_patch_faces"))
        row.update(parse_final_solver_residuals(case_dir / "log.foamRun"))
        row["status"] = "ok"
    except Exception as exc:  # noqa: BLE001
        row["status"] = "failed"
        row["error"] = f"{type(exc).__name__}: {exc}"
    return row


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run CFD-resolution OpenFOAM validation cases for NeedleTail.")
    parser.add_argument("--cases", nargs="+", choices=sorted(CASE_SOURCES), default=["final"], help="Cases to run.")
    parser.add_argument("--end-time", type=int, default=100, help="OpenFOAM steady iterations.")
    parser.add_argument("--write-interval", type=int, default=25, help="OpenFOAM write interval.")
    parser.add_argument("--timeout-s", type=int, default=7200, help="Timeout per case.")
    parser.add_argument("--skip-openfoam", action="store_true", help="Parse existing validation outputs without rerunning.")
    parser.add_argument("--render", action="store_true", help="Render VTK PNGs after successful runs.")
    args = parser.parse_args(argv)

    VALIDATION_ROOT.mkdir(parents=True, exist_ok=True)
    rows = []
    for case_name in args.cases:
        row = run_case(case_name, args.end_time, args.write_interval, args.timeout_s, args.skip_openfoam)
        rows.append(row)
        write_summary(rows)

    if args.render and any(row.get("status") == "ok" for row in rows):
        export_visualizations(VALIDATION_ROOT, timeout_s=900, clean=True)

    successful = sum(1 for row in rows if row.get("status") == "ok")
    print(f"Validation cases complete: {successful}/{len(rows)}")
    return 0 if successful == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
