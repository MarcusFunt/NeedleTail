from __future__ import annotations

import argparse
import json
import platform
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
RENDERER = PROJECT_ROOT / "scripts" / "render_openfoam_vtk.py"


def wsl_path(path: Path) -> str:
    resolved = path.resolve()
    if platform.system().lower() != "windows":
        return resolved.as_posix()
    drive = resolved.drive.rstrip(":").lower()
    relative = resolved.relative_to(resolved.anchor).as_posix()
    return f"/mnt/{drive}/{relative}"


def run_command(args: list[str], timeout_s: int) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, text=True, capture_output=True, check=True, timeout=timeout_s)


def run_foam_to_vtk(case_dir: Path, visualization_dir: Path, timeout_s: int) -> Path:
    log_path = visualization_dir / "log.foamToVTK"
    case_wsl = shlex.quote(wsl_path(case_dir))
    log_wsl = shlex.quote(wsl_path(log_path))
    script = (
        "set -eo pipefail; "
        "if [ -f /opt/openfoam13/etc/bashrc ]; then source /opt/openfoam13/etc/bashrc >/dev/null 2>&1; fi; "
        f"foamToVTK -case {case_wsl} -latestTime -nearCellValue -fields '(p U)' -useTimeName > {log_wsl} 2>&1"
    )
    run_command(["wsl", "-e", "bash", "-lc", script], timeout_s)
    return log_path


def run_renderer(case_dir: Path, visualization_dir: Path, label: str, timeout_s: int) -> dict[str, Any]:
    result = run_command(
        [
            "wsl",
            "-e",
            "python3",
            wsl_path(RENDERER),
            "--case-dir",
            wsl_path(case_dir),
            "--output-dir",
            wsl_path(visualization_dir),
            "--label",
            label,
        ],
        timeout_s,
    )
    manifest_path = visualization_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["renderer_stdout"] = result.stdout.strip()
    return manifest


def find_cases(root: Path) -> list[tuple[str, Path]]:
    cases: list[tuple[str, Path]] = []
    for iteration_dir in sorted(path for path in root.iterdir() if path.is_dir()):
        case_dir = iteration_dir / "openfoam"
        if (case_dir / "system" / "controlDict").exists() and any(path.name != "0" and path.is_dir() for path in case_dir.iterdir()):
            cases.append((iteration_dir.name, case_dir))
    return cases


def clean_previous_exports(case_dir: Path, visualization_dir: Path) -> None:
    vtk_dir = case_dir / "VTK"
    if vtk_dir.exists():
        shutil.rmtree(vtk_dir)
    if visualization_dir.exists():
        shutil.rmtree(visualization_dir)
    visualization_dir.mkdir(parents=True, exist_ok=True)


def relative(path_text: str | Path) -> str:
    text = str(path_text)
    normalized = text.replace("\\", "/")
    parts = normalized.split("/")
    if len(parts) > 3 and parts[0] == "" and parts[1] == "mnt" and len(parts[2]) == 1:
        path = Path(f"{parts[2].upper()}:/" + "/".join(parts[3:]))
    else:
        path = Path(text)
    try:
        return str(path.resolve().relative_to(PROJECT_ROOT)).replace("\\", "/")
    except ValueError:
        return str(path).replace("\\", "/")


def write_report(root: Path, rows: list[dict[str, Any]]) -> None:
    report_path = root / "visualizations_report.md"
    manifest_path = root / "visualizations_manifest.json"
    manifest_path.write_text(json.dumps(rows, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    lines = [
        "# OpenFOAM visualization exports",
        "",
        "Each case was exported with `foamToVTK -latestTime -nearCellValue -fields '(p U)' -useTimeName` and rendered with VTK offscreen rendering.",
        "",
        "| Simulation | VTK volume | Wall pressure | Wall speed | Horizontal speed slice | Vertical speed slice |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        if row.get("status") != "ok":
            lines.append(f"| {row['name']} | failed | {row.get('error', '')} |  |  |  |")
            continue
        images = {item["kind"]: item for item in row["manifest"]["images"]}
        vtk_volume = relative(row["manifest"]["vtk"]["volume"])
        wall_pressure = relative(images["wall pressure"]["file"])
        wall_speed = relative(images["wall near-cell speed"]["file"])
        top_slice = relative(images["horizontal midplane speed"]["file"])
        side_slice = relative(images["vertical midplane speed"]["file"])
        lines.append(
            f"| {row['name']} | [{Path(vtk_volume).name}]({vtk_volume}) | "
            f"[PNG]({wall_pressure}) | [PNG]({wall_speed}) | [PNG]({top_slice}) | [PNG]({side_slice}) |"
        )
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def export_visualizations(root: Path, timeout_s: int, clean: bool) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for name, case_dir in find_cases(root):
        visualization_dir = case_dir / "visualization"
        if clean:
            clean_previous_exports(case_dir, visualization_dir)
        else:
            visualization_dir.mkdir(parents=True, exist_ok=True)

        row: dict[str, Any] = {
            "name": name,
            "case_dir": relative(case_dir),
            "visualization_dir": relative(visualization_dir),
        }
        try:
            row["foam_to_vtk_log"] = relative(run_foam_to_vtk(case_dir, visualization_dir, timeout_s))
            row["manifest"] = run_renderer(case_dir, visualization_dir, name, timeout_s)
            row["status"] = "ok"
        except Exception as exc:  # noqa: BLE001
            row["status"] = "failed"
            row["error"] = f"{type(exc).__name__}: {exc}"
        rows.append(row)
        write_report(root, rows)
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export VTK and PNG OpenFOAM visualizations for NeedleTail CFD iterations.")
    parser.add_argument("--root", default="generated/cfd_iterations", help="Directory containing iteration OpenFOAM cases.")
    parser.add_argument("--timeout-s", type=int, default=300, help="Timeout per foamToVTK/render step.")
    parser.add_argument("--no-clean", action="store_true", help="Keep existing VTK/visualization outputs.")
    args = parser.parse_args(argv)

    root = (PROJECT_ROOT / args.root).resolve()
    rows = export_visualizations(root, timeout_s=args.timeout_s, clean=not args.no_clean)
    ok_count = sum(1 for row in rows if row.get("status") == "ok")
    print(f"Exported visualizations for {ok_count}/{len(rows)} cases under {root}")
    return 0 if ok_count == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
