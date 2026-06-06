from __future__ import annotations

import json
import argparse
from pathlib import Path
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from mpl_toolkits.mplot3d.art3d import Poly3DCollection
import numpy as np
import trimesh


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def load_report() -> dict:
    return json.loads((PROJECT_ROOT / "generated" / "metadata" / "geometry_report.json").read_text(encoding="utf-8"))


def load_mesh(path: Path) -> trimesh.Trimesh:
    mesh = trimesh.load(path, force="mesh")
    mesh.remove_unreferenced_vertices()
    mesh.fix_normals()
    return mesh


def add_mesh(ax, mesh: trimesh.Trimesh, base_color: tuple[float, float, float], alpha: float, max_faces: int) -> None:
    faces = np.asarray(mesh.faces)
    vertices = np.asarray(mesh.vertices)
    if len(faces) > max_faces:
        step = int(np.ceil(len(faces) / max_faces))
        faces = faces[::step]
    triangles = vertices[faces]
    normals = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    normal_len = np.linalg.norm(normals, axis=1)
    normals = normals / np.maximum(normal_len[:, None], 1e-9)
    light = np.array([0.35, -0.45, 0.82])
    light = light / np.linalg.norm(light)
    shade = np.clip(0.42 + 0.58 * (normals @ light), 0.24, 1.0)
    colors = np.column_stack(
        [
            np.clip(base_color[0] * shade, 0, 1),
            np.clip(base_color[1] * shade, 0, 1),
            np.clip(base_color[2] * shade, 0, 1),
            np.full(len(faces), alpha),
        ]
    )
    collection = Poly3DCollection(triangles, facecolors=colors, edgecolors="none", linewidths=0)
    collection.set_zsort("average")
    ax.add_collection3d(collection)


def add_motor_visuals(ax, report: dict) -> None:
    motor_cfg = report.get("motor_geometry", {})
    radius = float(motor_cfg.get("bell_diameter_mm", 18.6)) / 2.0
    length = float(motor_cfg.get("visual_length_mm", motor_cfg.get("overall_length_mm", 14.8)))
    theta = np.linspace(0.0, 2.0 * np.pi, 96, endpoint=False)

    for motor in report["motor_positions"]:
        x0, y, z = motor["mounting_face_position_mm"]
        x1 = x0 + length
        side_polys = []
        for a0, a1 in zip(theta, np.roll(theta, -1)):
            side_polys.append(
                np.array(
                    [
                        [x0, y + radius * np.cos(a0), z + radius * np.sin(a0)],
                        [x1, y + radius * np.cos(a0), z + radius * np.sin(a0)],
                        [x1, y + radius * np.cos(a1), z + radius * np.sin(a1)],
                        [x0, y + radius * np.cos(a1), z + radius * np.sin(a1)],
                    ]
                )
            )
        side_collection = Poly3DCollection(
            side_polys,
            facecolors=[(0.18, 0.19, 0.19, 0.98)],
            edgecolors=[(0.08, 0.09, 0.09, 0.34)],
            linewidths=0.20,
        )
        side_collection.set_zsort("average")
        ax.add_collection3d(side_collection)


def add_propeller_visuals(ax, report: dict) -> None:
    for prop in report["propeller_positions"]:
        x, y, z = prop["position_mm"]
        radius = prop["diameter_mm"] / 2.0
        center = np.array([x, y, z], dtype=float)
        blade_count = int(prop.get("blades", 2) or 2)
        base_angle = 0.45 if prop.get("direction", 1) > 0 else -0.25

        ring_polys = []
        ring_x = x + 1.2
        outer_radius = 14.0
        inner_radius = 8.2
        for a0, a1 in zip(np.linspace(0.0, 2.0 * np.pi, 96, endpoint=False), np.linspace(2.0 * np.pi / 96.0, 2.0 * np.pi, 96, endpoint=True)):
            ring_polys.append(
                np.array(
                    [
                        [ring_x, y + outer_radius * np.cos(a0), z + outer_radius * np.sin(a0)],
                        [ring_x, y + outer_radius * np.cos(a1), z + outer_radius * np.sin(a1)],
                        [ring_x, y + inner_radius * np.cos(a1), z + inner_radius * np.sin(a1)],
                        [ring_x, y + inner_radius * np.cos(a0), z + inner_radius * np.sin(a0)],
                    ]
                )
            )
        ring_collection = Poly3DCollection(
            ring_polys,
            facecolors=[(0.0, 0.18, 0.95, 0.96)],
            edgecolors=[(0.02, 0.05, 0.20, 0.55)],
            linewidths=0.35,
        )
        ring_collection.set_zsort("average")
        ax.add_collection3d(ring_collection)

        blade_polys = []
        for blade_index in range(blade_count):
            angle = base_angle + blade_index * 2.0 * np.pi / blade_count
            radial = np.array([0.0, np.cos(angle), np.sin(angle)])
            tangent = np.array([0.0, -np.sin(angle), np.cos(angle)])
            root_r = 10.0
            tip_r = radius
            root_half = 3.2
            tip_half = 4.9
            blade_polys.append(
                np.array(
                    [
                        center + radial * root_r - tangent * root_half,
                        center + radial * tip_r - tangent * tip_half,
                        center + radial * tip_r + tangent * tip_half,
                        center + radial * root_r + tangent * root_half,
                    ]
                )
            )
        blade_collection = Poly3DCollection(blade_polys, facecolors=[(0.24, 0.86, 0.34, 0.48)], edgecolors=[(0.07, 0.34, 0.10, 0.72)], linewidths=0.8)
        blade_collection.set_zsort("average")
        ax.add_collection3d(blade_collection)


def set_equal_axes(ax, meshes: list[trimesh.Trimesh], report: dict) -> None:
    points = [mesh.bounds for mesh in meshes]
    for prop in report["propeller_positions"]:
        x, y, z = prop["position_mm"]
        radius = prop["diameter_mm"] / 2.0
        points.append(np.array([[x, y - radius, z - radius], [x, y + radius, z + radius]]))
    bounds = np.vstack(points)
    min_v = bounds.min(axis=0)
    max_v = bounds.max(axis=0)
    center = (min_v + max_v) / 2.0
    span = max(float((max_v - min_v).max()), 1.0) * 1.08
    ax.set_xlim(center[0] - span / 2.0, center[0] + span / 2.0)
    ax.set_ylim(center[1] - span / 2.0, center[1] + span / 2.0)
    ax.set_zlim(center[2] - span / 2.0, center[2] + span / 2.0)
    ax.set_box_aspect([1, 1, 1])


def main() -> int:
    parser = argparse.ArgumentParser(description="Render the generated NeedleTail full assembly.")
    parser.add_argument("--output", default="generated/render/full_assembly.png")
    parser.add_argument("--elev", type=float, default=24.0)
    parser.add_argument("--azim", type=float, default=-42.0)
    args = parser.parse_args()
    output = Path(args.output)
    if not output.is_absolute():
        output = PROJECT_ROOT / output

    report = load_report()
    body = load_mesh(PROJECT_ROOT / "generated" / "mesh" / "needletail_cfd_clean.stl")

    fig = plt.figure(figsize=(12, 12), dpi=220)
    ax = fig.add_subplot(111, projection="3d")
    fig.patch.set_facecolor("#f4f7fa")
    ax.set_facecolor("#f4f7fa")

    add_mesh(ax, body, (0.38, 0.39, 0.36), 1.0, max_faces=180000)
    add_propeller_visuals(ax, report)

    set_equal_axes(ax, [body], report)
    ax.view_init(elev=args.elev, azim=args.azim, roll=0)
    ax.set_proj_type("ortho")
    ax.axis("off")
    fig.tight_layout(pad=0)
    output.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output, facecolor=fig.get_facecolor(), bbox_inches="tight", pad_inches=0.02)
    plt.close(fig)
    print(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
