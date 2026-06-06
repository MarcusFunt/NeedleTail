from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile

import yaml


def main() -> int:
    parser = argparse.ArgumentParser(description="Convert the authoritative XING2 STEP motor to an STL reference mesh.")
    parser.add_argument("--config", default="config/needletail.yaml")
    parser.add_argument("--step", help="Override STEP source path.")
    parser.add_argument("--output", help="Override STL output path.")
    parser.add_argument("--tolerance", type=float, default=0.18, help="STL linear deflection tolerance in mm.")
    parser.add_argument("--angular-tolerance", type=float, default=0.35, help="STL angular deflection tolerance in radians.")
    parser.add_argument(
        "--clip-radius",
        type=float,
        default=12.0,
        help="Radial clip radius around the motor shaft axis after alignment. Set 0 to keep wires/details.",
    )
    args = parser.parse_args()

    cfg = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    step_path = Path(args.step or cfg["assets"]["motor_step_source"])
    output_path = Path(args.output or cfg["assets"]["motor_reference_stl"])
    output_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        import cadquery as cq
    except ImportError:
        print(
            "CadQuery is not installed in this Python environment. Install CadQuery or use FreeCAD to convert "
            f"`{step_path}` to `{output_path}`. The main generator will use the smooth motor envelope until this STL exists.",
            file=sys.stderr,
        )
        return 2

    workplane = cq.importers.importStep(str(step_path))
    native_bbox = workplane.val().BoundingBox()

    # The uploaded XING2 STEP imports with the motor shaft along native Z. The long
    # Y extent is wiring, not the thrust axis. Rotate native +Z to aircraft +X, then
    # translate the rear/mounting side to X=0 so OpenSCAD can place the motor by
    # mounting-face position.
    aligned = workplane.rotate((0, 0, 0), (0, 1, 0), 90)
    aligned_bbox = aligned.val().BoundingBox()
    aligned = aligned.translate((-aligned_bbox.xmin, 0, 0))
    final_bbox = aligned.val().BoundingBox()

    face_count_before_clip = None
    face_count_after_clip = None
    if args.clip_radius and args.clip_radius > 0:
        with tempfile.TemporaryDirectory() as tmpdir:
            temporary_stl = Path(tmpdir) / "motor_unclipped.stl"
            cq.exporters.export(
                aligned,
                str(temporary_stl),
                tolerance=args.tolerance,
                angularTolerance=args.angular_tolerance,
            )
            face_count_before_clip, face_count_after_clip, clipped_bbox = radial_clip_stl(
                temporary_stl,
                output_path,
                args.clip_radius,
            )
    else:
        cq.exporters.export(
            aligned,
            str(output_path),
            tolerance=args.tolerance,
            angularTolerance=args.angular_tolerance,
        )
        clipped_bbox = {
            "xmin": final_bbox.xmin,
            "xmax": final_bbox.xmax,
            "ymin": final_bbox.ymin,
            "ymax": final_bbox.ymax,
            "zmin": final_bbox.zmin,
            "zmax": final_bbox.zmax,
            "xlen": final_bbox.xlen,
            "ylen": final_bbox.ylen,
            "zlen": final_bbox.zlen,
        }
    metadata = {
        "source_step": str(step_path),
        "output_stl": str(output_path),
        "stl_tolerance_mm": args.tolerance,
        "stl_angular_tolerance_rad": args.angular_tolerance,
        "radial_clip_radius_mm": args.clip_radius,
        "faces_before_clip": face_count_before_clip,
        "faces_after_clip": face_count_after_clip,
        "native_bounding_box_mm": {
            "xlen": native_bbox.xlen,
            "ylen": native_bbox.ylen,
            "zlen": native_bbox.zlen,
            "xmin": native_bbox.xmin,
            "xmax": native_bbox.xmax,
            "ymin": native_bbox.ymin,
            "ymax": native_bbox.ymax,
            "zmin": native_bbox.zmin,
            "zmax": native_bbox.zmax,
        },
        "aligned_unclipped_bounding_box_mm": {
            "xlen": final_bbox.xlen,
            "ylen": final_bbox.ylen,
            "zlen": final_bbox.zlen,
            "xmin": final_bbox.xmin,
            "xmax": final_bbox.xmax,
            "ymin": final_bbox.ymin,
            "ymax": final_bbox.ymax,
            "zmin": final_bbox.zmin,
            "zmax": final_bbox.zmax,
        },
        "aligned_output_bounding_box_mm": clipped_bbox,
        "inferred_reference_geometry": {
            "native_axis": "Z",
            "aircraft_axis": "+X",
            "front_side_in_native_step": "+Z",
            "mounting_face_reference": "aligned STL rear face at X=0",
            "overall_length_mm": clipped_bbox["xlen"],
            "overall_diameter_mm": max(clipped_bbox["ylen"], clipped_bbox["zlen"]),
        },
        "openscad_placement": {
            "translate_to": "needletail_motor_mounting_face_positions[i]",
            "additional_rotation_required": False,
        },
        "notes": [
            "This STL is intended as an aerodynamic and packaging reference.",
            "Fine screw, bearing, and engraving details remain present in the authoritative STEP-derived mesh.",
            "Use motor_mode=\"envelope\" for CFD unless the accurate mesh has been separately simplified and cleaned.",
        ],
    }
    (output_path.parent / "motor_reference_metadata.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {output_path}")
    return 0


def radial_clip_stl(input_path: Path, output_path: Path, clip_radius: float) -> tuple[int, int, dict]:
    import numpy as np
    import trimesh

    mesh = trimesh.load(input_path, force="mesh")
    face_count_before = int(len(mesh.faces))
    vertices = np.asarray(mesh.vertices)
    radius = np.sqrt(vertices[:, 1] ** 2 + vertices[:, 2] ** 2)
    keep = np.all(radius[mesh.faces] <= clip_radius, axis=1)
    mesh.update_faces(keep)
    mesh.remove_unreferenced_vertices()
    mesh.export(output_path)
    bounds = mesh.bounds
    bbox = {
        "xmin": float(bounds[0][0]),
        "xmax": float(bounds[1][0]),
        "ymin": float(bounds[0][1]),
        "ymax": float(bounds[1][1]),
        "zmin": float(bounds[0][2]),
        "zmax": float(bounds[1][2]),
        "xlen": float(bounds[1][0] - bounds[0][0]),
        "ylen": float(bounds[1][1] - bounds[0][1]),
        "zlen": float(bounds[1][2] - bounds[0][2]),
    }
    return face_count_before, int(len(mesh.faces)), bbox


if __name__ == "__main__":
    raise SystemExit(main())
