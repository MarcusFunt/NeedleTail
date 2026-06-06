from __future__ import annotations

import html
import json
import math
from pathlib import Path
from typing import Iterable

import numpy as np

from .geometry import MeshData


def ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def clean_float(value: float) -> str:
    if abs(value) < 5e-8:
        value = 0.0
    return f"{value:.6f}".rstrip("0").rstrip(".") or "0"


def write_json(path: Path, payload: dict) -> None:
    ensure_dir(path.parent)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def write_svg_loop(path: Path, points: np.ndarray, title: str, stroke: str = "#1b1f24") -> None:
    ensure_dir(path.parent)
    pts = np.array(points, dtype=float)
    if pts.shape[1] != 2:
        raise ValueError("SVG loop export expects 2D points")

    min_xy = pts.min(axis=0)
    max_xy = pts.max(axis=0)
    margin = max(float(np.ptp(pts[:, 0])), float(np.ptp(pts[:, 1])), 1.0) * 0.08
    min_x = min_xy[0] - margin
    max_x = max_xy[0] + margin
    min_y = min_xy[1] - margin
    max_y = max_xy[1] + margin
    width = max_x - min_x
    height = max_y - min_y

    def transform(point: np.ndarray) -> tuple[float, float]:
        x = point[0]
        y = -point[1]
        return x, y

    transformed = np.array([transform(p) for p in pts])
    tmin = transformed.min(axis=0)
    tmax = transformed.max(axis=0)
    view_min_x = tmin[0] - margin
    view_max_x = tmax[0] + margin
    view_min_y = tmin[1] - margin
    view_max_y = tmax[1] + margin
    path_d = " ".join(
        ("M" if idx == 0 else "L") + f" {clean_float(x)} {clean_float(y)}"
        for idx, (x, y) in enumerate(transformed)
    )
    datum = [
        f'<line x1="{clean_float(view_min_x)}" y1="0" x2="{clean_float(view_max_x)}" y2="0" stroke="#c7ccd1" stroke-width="0.12"/>',
        f'<line x1="0" y1="{clean_float(view_min_y)}" x2="0" y2="{clean_float(view_max_y)}" stroke="#c7ccd1" stroke-width="0.12"/>',
    ]
    svg = f'''<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg"
     width="{clean_float(width)}mm"
     height="{clean_float(height)}mm"
     viewBox="{clean_float(view_min_x)} {clean_float(view_min_y)} {clean_float(view_max_x - view_min_x)} {clean_float(view_max_y - view_min_y)}">
  <metadata>{html.escape(title)}</metadata>
  <g fill="none" stroke-linejoin="round" stroke-linecap="round">
    {"".join(datum)}
    <path d="{path_d} Z" fill="#dce9f7" fill-opacity="0.42" stroke="{stroke}" stroke-width="0.25"/>
  </g>
</svg>
'''
    path.write_text(svg, encoding="utf-8")


def write_dxf(path: Path, loops: Iterable[tuple[str, np.ndarray]]) -> None:
    ensure_dir(path.parent)
    lines: list[str] = ["0", "SECTION", "2", "ENTITIES"]
    for layer_name, points in loops:
        safe_layer = "".join(ch if ch.isalnum() or ch in "_-" else "_" for ch in layer_name)[:80]
        pts = np.array(points, dtype=float)
        lines.extend(["0", "POLYLINE", "8", safe_layer, "66", "1", "70", "1"])
        for point in pts:
            lines.extend(["0", "VERTEX", "8", safe_layer, "10", clean_float(point[0]), "20", clean_float(point[1]), "30", "0"])
        lines.extend(["0", "SEQEND"])
    lines.extend(["0", "ENDSEC", "0", "EOF"])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_stl(path: Path, mesh: MeshData) -> dict:
    ensure_dir(path.parent)
    tri = mesh.to_trimesh()
    tri.export(path)
    return mesh_stats(mesh.name, tri)


def write_ascii_stl(path: Path, mesh: MeshData, scale: float = 1.0, solid_name: str | None = None) -> dict:
    ensure_dir(path.parent)
    vertices = np.array(mesh.vertices, dtype=float) * scale
    faces = np.array(mesh.faces, dtype=int)
    name = solid_name or mesh.name
    with path.open("w", encoding="ascii") as handle:
        handle.write(f"solid {name}\n")
        for a, b, c in faces:
            p0, p1, p2 = vertices[[a, b, c]]
            normal = np.cross(p1 - p0, p2 - p0)
            length = float(np.linalg.norm(normal))
            if length > 0:
                normal = normal / length
            else:
                normal = np.array([0.0, 0.0, 0.0])
            handle.write(f"  facet normal {normal[0]:.12g} {normal[1]:.12g} {normal[2]:.12g}\n")
            handle.write("    outer loop\n")
            handle.write(f"      vertex {p0[0]:.12g} {p0[1]:.12g} {p0[2]:.12g}\n")
            handle.write(f"      vertex {p1[0]:.12g} {p1[1]:.12g} {p1[2]:.12g}\n")
            handle.write(f"      vertex {p2[0]:.12g} {p2[1]:.12g} {p2[2]:.12g}\n")
            handle.write("    endloop\n")
            handle.write("  endfacet\n")
        handle.write(f"endsolid {name}\n")

    import trimesh

    tri = trimesh.load_mesh(path, process=True)
    return mesh_stats(f"{mesh.name}_scaled_{clean_float(scale)}", tri)


def mesh_stats(name: str, tri) -> dict:
    bounds = tri.bounds.tolist() if len(tri.vertices) else [[0, 0, 0], [0, 0, 0]]
    size = (tri.bounds[1] - tri.bounds[0]).tolist() if len(tri.vertices) else [0, 0, 0]
    return {
        "name": name,
        "vertices": int(len(tri.vertices)),
        "faces": int(len(tri.faces)),
        "bounds": {"min": bounds[0], "max": bounds[1], "size": size},
        "is_watertight": bool(tri.is_watertight),
        "euler_number": int(tri.euler_number) if tri.euler_number is not None else None,
        "body_count": int(len(tri.split(only_watertight=False))) if len(tri.faces) else 0,
        "area_mm2": float(tri.area) if math.isfinite(float(tri.area)) else None,
        "volume_mm3": float(tri.volume) if tri.is_watertight else None,
    }


def write_scad_mesh(path: Path, variable_prefix: str, module_name: str, mesh: MeshData) -> None:
    ensure_dir(path.parent)
    points = ",\n".join(
        f"  [{clean_float(x)}, {clean_float(y)}, {clean_float(z)}]" for x, y, z in mesh.vertices
    )
    faces = ",\n".join(f"  [{a}, {b}, {c}]" for a, b, c in mesh.faces)
    text = f"""// Generated by NeedleTail. Source geometry lives in config/needletail.yaml.
{variable_prefix}_points = [
{points}
];

{variable_prefix}_faces = [
{faces}
];

module {module_name}() {{
  polyhedron(points={variable_prefix}_points, faces={variable_prefix}_faces, convexity=10);
}}
"""
    path.write_text(text, encoding="utf-8")


def write_preview_png(path: Path, mesh: MeshData, view: str) -> None:
    ensure_dir(path.parent)
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.collections import LineCollection
    from mpl_toolkits.mplot3d.art3d import Poly3DCollection

    vertices = np.array(mesh.vertices, dtype=float)
    faces = np.array(mesh.faces, dtype=int)
    if not len(vertices) or not len(faces):
        return

    fig = plt.figure(figsize=(7, 7), dpi=160)
    if view in {"top", "side", "front"}:
        axes = {"top": (0, 1), "side": (0, 2), "front": (1, 2)}[view]
        ax = fig.add_subplot(111)
        edges = set()
        for a, b, c in faces:
            for edge in [(a, b), (b, c), (c, a)]:
                edges.add(tuple(sorted(edge)))
        segments = [(vertices[a, axes], vertices[b, axes]) for a, b in edges]
        ax.add_collection(LineCollection(segments, colors="#27313b", linewidths=0.18, alpha=0.55))
        projected = vertices[:, axes]
        min_xy = projected.min(axis=0)
        max_xy = projected.max(axis=0)
        center = (min_xy + max_xy) / 2.0
        span = max(float((max_xy - min_xy).max()), 1.0)
        pad = span * 0.08
        ax.set_xlim(center[0] - span / 2.0 - pad, center[0] + span / 2.0 + pad)
        ax.set_ylim(center[1] - span / 2.0 - pad, center[1] + span / 2.0 + pad)
        ax.set_aspect("equal", adjustable="box")
        ax.axis("off")
    else:
        ax = fig.add_subplot(111, projection="3d")
        step = max(1, len(faces) // 4500)
        sampled_faces = faces[::step]
        polys = vertices[sampled_faces]
        collection = Poly3DCollection(polys, linewidths=0.02, alpha=0.92)
        collection.set_facecolor("#cfdbe5")
        collection.set_edgecolor("#5f6c76")
        ax.add_collection3d(collection)
        min_v = vertices.min(axis=0)
        max_v = vertices.max(axis=0)
        center = (min_v + max_v) / 2.0
        span = max(float((max_v - min_v).max()), 1.0)
        ax.set_xlim(center[0] - span / 2, center[0] + span / 2)
        ax.set_ylim(center[1] - span / 2, center[1] + span / 2)
        ax.set_zlim(center[2] - span / 2, center[2] + span / 2)
        ax.set_box_aspect([1, 1, 1])
        ax.view_init(elev=24, azim=-45)
        ax.axis("off")
    fig.tight_layout(pad=0)
    fig.savefig(path, transparent=False, facecolor="#f7f9fb")
    plt.close(fig)
