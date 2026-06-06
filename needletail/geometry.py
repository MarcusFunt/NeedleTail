from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Iterable

import numpy as np


Vector = tuple[float, float, float]
Face = tuple[int, int, int]


@dataclass
class MeshData:
    name: str
    vertices: list[Vector] = field(default_factory=list)
    faces: list[Face] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)

    def add_vertex(self, point: Iterable[float]) -> int:
        point = tuple(float(v) for v in point)
        self.vertices.append(point)  # type: ignore[arg-type]
        return len(self.vertices) - 1

    def add_face(self, a: int, b: int, c: int) -> None:
        if a != b and b != c and c != a:
            self.faces.append((int(a), int(b), int(c)))

    def extend(self, other: "MeshData") -> None:
        offset = len(self.vertices)
        self.vertices.extend(other.vertices)
        self.faces.extend((a + offset, b + offset, c + offset) for a, b, c in other.faces)

    def transformed(self, matrix: np.ndarray, name: str | None = None) -> "MeshData":
        mesh = MeshData(name or self.name, metadata=dict(self.metadata))
        for vertex in self.vertices:
            p = np.array([vertex[0], vertex[1], vertex[2], 1.0])
            mesh.vertices.append(tuple((matrix @ p)[:3]))
        mesh.faces = list(self.faces)
        return mesh

    def bounds(self) -> dict[str, list[float]]:
        if not self.vertices:
            return {"min": [0.0, 0.0, 0.0], "max": [0.0, 0.0, 0.0], "size": [0.0, 0.0, 0.0]}
        points = np.array(self.vertices, dtype=float)
        min_v = points.min(axis=0)
        max_v = points.max(axis=0)
        return {
            "min": min_v.round(6).tolist(),
            "max": max_v.round(6).tolist(),
            "size": (max_v - min_v).round(6).tolist(),
        }

    def to_trimesh(self):
        import trimesh

        mesh = trimesh.Trimesh(vertices=np.array(self.vertices), faces=np.array(self.faces), process=False)
        if hasattr(mesh, "remove_degenerate_faces"):
            mesh.remove_degenerate_faces()
        else:
            mesh.update_faces(mesh.nondegenerate_faces())
        if hasattr(mesh, "remove_duplicate_faces"):
            mesh.remove_duplicate_faces()
        else:
            mesh.update_faces(mesh.unique_faces())
        mesh.remove_unreferenced_vertices()
        mesh.fix_normals()
        return mesh

    @classmethod
    def from_trimesh(cls, name: str, mesh) -> "MeshData":
        return cls(
            name=name,
            vertices=[tuple(float(v) for v in vertex) for vertex in mesh.vertices.tolist()],
            faces=[tuple(int(i) for i in face) for face in mesh.faces.tolist()],
        )


def combine_meshes(name: str, meshes: Iterable[MeshData]) -> MeshData:
    combined = MeshData(name)
    for mesh in meshes:
        combined.extend(mesh)
    return combined


def naca4_loop(code: str | int, samples_per_side: int, trailing_edge: str = "finite") -> np.ndarray:
    """Return an ordered NACA four-digit closed loop: upper TE->LE, lower LE->TE."""
    text = str(code).strip().upper().replace("NACA", "").replace(" ", "")
    if len(text) > 4:
        text = text[-4:]
    text = text.zfill(4)
    if len(text) != 4 or not text.isdigit():
        raise ValueError(f"Expected a NACA four-digit code, got {code!r}")

    m = int(text[0]) / 100.0
    p = int(text[1]) / 10.0
    t = int(text[2:]) / 100.0

    theta = np.linspace(0.0, math.pi, samples_per_side)
    x = (1.0 - np.cos(theta)) / 2.0
    closed = trailing_edge == "closed"
    te_coeff = -0.1036 if closed else -0.1015
    yt = 5.0 * t * (
        0.2969 * np.sqrt(np.maximum(x, 0.0))
        - 0.1260 * x
        - 0.3516 * x**2
        + 0.2843 * x**3
        + te_coeff * x**4
    )

    yc = np.zeros_like(x)
    dyc = np.zeros_like(x)
    if m > 0 and p > 0:
        before = x < p
        after = ~before
        yc[before] = m / p**2 * (2 * p * x[before] - x[before] ** 2)
        yc[after] = m / (1 - p) ** 2 * ((1 - 2 * p) + 2 * p * x[after] - x[after] ** 2)
        dyc[before] = 2 * m / p**2 * (p - x[before])
        dyc[after] = 2 * m / (1 - p) ** 2 * (p - x[after])

    angle = np.arctan(dyc)
    xu = x - yt * np.sin(angle)
    yu = yc + yt * np.cos(angle)
    xl = x + yt * np.sin(angle)
    yl = yc - yt * np.cos(angle)

    upper = np.column_stack([xu[::-1], yu[::-1]])
    lower = np.column_stack([xl[1:], yl[1:]])
    return np.vstack([upper, lower])


def resample_closed_loop(points: np.ndarray, count: int) -> np.ndarray:
    """Resample a 2D or 3D closed loop to an exact vertex count."""
    pts = np.array(points, dtype=float)
    if len(pts) < 3:
        raise ValueError("A closed loop needs at least three points")
    closed = np.vstack([pts, pts[0]])
    lengths = np.linalg.norm(np.diff(closed, axis=0), axis=1)
    perimeter = float(lengths.sum())
    if perimeter <= 0:
        raise ValueError("Cannot resample a zero-length loop")
    cumulative = np.concatenate([[0.0], np.cumsum(lengths)])
    targets = np.linspace(0.0, perimeter, count, endpoint=False)

    result = []
    segment = 0
    for target in targets:
        while segment < len(lengths) - 1 and cumulative[segment + 1] < target:
            segment += 1
        span = lengths[segment]
        alpha = 0.0 if span == 0 else (target - cumulative[segment]) / span
        result.append(closed[segment] * (1.0 - alpha) + closed[segment + 1] * alpha)
    return np.array(result)


def superellipse_loop_2d(a: float, b: float, exponent: float, count: int) -> np.ndarray:
    theta = np.linspace(0.0, 2.0 * math.pi, count, endpoint=False)
    cos_t = np.cos(theta)
    sin_t = np.sin(theta)
    power = 2.0 / exponent
    x = a * np.sign(cos_t) * np.abs(cos_t) ** power
    y = b * np.sign(sin_t) * np.abs(sin_t) ** power
    return np.column_stack([x, y])


def rotate_vector(vector: np.ndarray, axis: np.ndarray, angle_deg: float) -> np.ndarray:
    angle = math.radians(angle_deg)
    if abs(angle) < 1e-12:
        return vector
    axis = axis / np.linalg.norm(axis)
    return (
        vector * math.cos(angle)
        + np.cross(axis, vector) * math.sin(angle)
        + axis * np.dot(axis, vector) * (1.0 - math.cos(angle))
    )


def airfoil_loop_to_world(
    loop_2d: np.ndarray,
    center: np.ndarray,
    chord: float,
    chord_reference: float,
    thickness_scale: float,
    span_axis: np.ndarray,
    thickness_axis: np.ndarray,
    incidence_deg: float,
    trailing_edge_thickness_mm: float,
) -> np.ndarray:
    chord_axis = np.array([1.0, 0.0, 0.0])
    span_axis = span_axis / np.linalg.norm(span_axis)
    thickness_axis = thickness_axis / np.linalg.norm(thickness_axis)
    points = []
    for x_norm, y_norm in loop_2d:
        y_eff = float(y_norm)
        if x_norm > 0.998 and trailing_edge_thickness_mm > 0:
            half_te = trailing_edge_thickness_mm / (2.0 * chord)
            y_eff = math.copysign(max(abs(y_eff), half_te), y_eff if y_eff != 0 else 1.0)
        local = chord_axis * ((x_norm - chord_reference) * chord) + thickness_axis * (y_eff * chord * thickness_scale)
        rotated = rotate_vector(local, span_axis, incidence_deg)
        points.append(center + rotated)
    return np.array(points)


def loft_mesh(name: str, loops: list[np.ndarray], cap_start: bool = True, cap_end: bool = True) -> MeshData:
    if len(loops) < 2:
        raise ValueError(f"{name} needs at least two loops")
    counts = {len(loop) for loop in loops}
    if len(counts) != 1:
        raise ValueError(f"{name} loops have mismatched vertex counts: {sorted(counts)}")

    mesh = MeshData(name)
    loop_count = len(loops[0])
    for loop in loops:
        for point in loop:
            mesh.add_vertex(point)

    for station in range(len(loops) - 1):
        base = station * loop_count
        next_base = (station + 1) * loop_count
        for j in range(loop_count):
            a = base + j
            b = base + (j + 1) % loop_count
            c = next_base + j
            d = next_base + (j + 1) % loop_count
            mesh.add_face(a, b, d)
            mesh.add_face(a, d, c)

    if cap_start:
        center = mesh.add_vertex(np.mean(loops[0], axis=0))
        for j in range(loop_count):
            mesh.add_face(center, (j + 1) % loop_count, j)
    if cap_end:
        start = (len(loops) - 1) * loop_count
        center = mesh.add_vertex(np.mean(loops[-1], axis=0))
        for j in range(loop_count):
            mesh.add_face(center, start + j, start + (j + 1) % loop_count)

    return mesh


def cylinder_x_mesh(
    name: str,
    x0: float,
    x1: float,
    center_y: float,
    center_z: float,
    diameter: float,
    segments: int,
) -> MeshData:
    radius = diameter / 2.0
    loops = []
    for x in [x0, x1]:
        circle = superellipse_loop_2d(radius, radius, 2.0, segments)
        loops.append(np.column_stack([np.full(segments, x), circle[:, 0] + center_y, circle[:, 1] + center_z]))
    return loft_mesh(name, loops, cap_start=True, cap_end=True)


def annular_cylinder_x_mesh(
    name: str,
    x0: float,
    x1: float,
    center_y: float,
    center_z: float,
    outer_diameter: float,
    inner_diameter: float,
    segments: int,
) -> MeshData:
    outer_radius = outer_diameter / 2.0
    inner_radius = inner_diameter / 2.0
    if inner_radius <= 0 or inner_radius >= outer_radius:
        return cylinder_x_mesh(name, x0, x1, center_y, center_z, outer_diameter, segments)

    mesh = MeshData(name)
    angles = np.linspace(0.0, 2.0 * math.pi, segments, endpoint=False)
    for x in [x0, x1]:
        for radius in [outer_radius, inner_radius]:
            for angle in angles:
                mesh.add_vertex((x, center_y + radius * math.cos(angle), center_z + radius * math.sin(angle)))

    def idx(station: int, ring: int, j: int) -> int:
        return station * segments * 2 + ring * segments + (j % segments)

    for j in range(segments):
        jn = (j + 1) % segments
        outer_0 = idx(0, 0, j)
        outer_0n = idx(0, 0, jn)
        outer_1 = idx(1, 0, j)
        outer_1n = idx(1, 0, jn)
        inner_0 = idx(0, 1, j)
        inner_0n = idx(0, 1, jn)
        inner_1 = idx(1, 1, j)
        inner_1n = idx(1, 1, jn)

        mesh.add_face(outer_0, outer_0n, outer_1n)
        mesh.add_face(outer_0, outer_1n, outer_1)
        mesh.add_face(inner_0, inner_1n, inner_0n)
        mesh.add_face(inner_0, inner_1, inner_1n)

        mesh.add_face(outer_0, inner_0n, outer_0n)
        mesh.add_face(outer_0, inner_0, inner_0n)
        mesh.add_face(outer_1, outer_1n, inner_1n)
        mesh.add_face(outer_1, inner_1n, inner_1)

    return mesh


def motor_envelope_mesh(
    name: str,
    mount_x: float,
    center_y: float,
    center_z: float,
    bell_diameter: float,
    bell_length: float,
    shaft_diameter: float,
    shaft_length: float,
    segments: int,
    front_fairing_length: float = 0.0,
    front_fairing_tip_diameter: float = 0.0,
    front_fairing_profile_power: float = 1.0,
    front_fairing_stations: int = 9,
) -> MeshData:
    stations = [
        (mount_x, bell_diameter * 0.82),
        (mount_x + bell_length * 0.08, bell_diameter),
        (mount_x + bell_length * 0.88, bell_diameter),
        (mount_x + bell_length, bell_diameter * 0.86),
    ]
    loops = []
    for x, diameter in stations:
        circle = superellipse_loop_2d(diameter / 2.0, diameter / 2.0, 2.0, segments)
        loops.append(np.column_stack([np.full(segments, x), circle[:, 0] + center_y, circle[:, 1] + center_z]))
    bell = loft_mesh(f"{name}_bell", loops, cap_start=True, cap_end=True)
    components = [bell]
    if front_fairing_length > 0 and front_fairing_tip_diameter > 0:
        base_x = mount_x + bell_length
        tip_x = base_x + front_fairing_length
        base_radius = bell_diameter * 0.43
        tip_radius = min(front_fairing_tip_diameter / 2.0, base_radius * 0.92)
        profile_power = max(0.35, float(front_fairing_profile_power))
        fairing_loops = []
        for u in np.linspace(0.0, 1.0, max(3, int(front_fairing_stations))):
            radius = tip_radius + (base_radius - tip_radius) * math.cos(u * math.pi / 2.0) ** profile_power
            circle = superellipse_loop_2d(radius, radius, 2.0, segments)
            fairing_loops.append(np.column_stack([np.full(segments, base_x + (tip_x - base_x) * u), circle[:, 0] + center_y, circle[:, 1] + center_z]))
        components.append(loft_mesh(f"{name}_front_fairing", fairing_loops, cap_start=True, cap_end=True))
    if shaft_length > 0 and shaft_diameter > 0:
        components.append(
            cylinder_x_mesh(
                f"{name}_shaft",
                mount_x + bell_length,
                mount_x + bell_length + shaft_length,
                center_y,
                center_z,
                shaft_diameter,
                segments,
            )
        )
    combined = combine_meshes(name, components)
    combined.metadata["representation"] = "smooth motor envelope"
    if front_fairing_length > 0 and front_fairing_tip_diameter > 0:
        combined.metadata["front_fairing"] = {
            "length_mm": float(front_fairing_length),
            "tip_diameter_mm": float(front_fairing_tip_diameter),
            "profile_power": float(front_fairing_profile_power),
        }
    return combined


def disc_x_mesh(
    name: str,
    x_center: float,
    center_y: float,
    center_z: float,
    diameter: float,
    thickness: float,
    segments: int,
) -> MeshData:
    return cylinder_x_mesh(
        name,
        x_center - thickness / 2.0,
        x_center + thickness / 2.0,
        center_y,
        center_z,
        diameter,
        segments,
    )


def propeller_blade_visual_mesh(
    name: str,
    x_center: float,
    center_y: float,
    center_z: float,
    diameter: float,
    hub_diameter: float,
    blade_count: int,
    direction: int,
    chord_fraction: float,
    radial_segments: int,
) -> MeshData:
    mesh = MeshData(name)
    radius = diameter / 2.0
    root_radius = max(hub_diameter * 0.48, 4.0)
    if root_radius >= radius:
        return mesh

    max_full_chord = max(7.0, diameter * chord_fraction * 0.46)
    blade_thickness = max(0.85, diameter * 0.010)
    x_axis = np.array([1.0, 0.0, 0.0])
    center = np.array([x_center, center_y, center_z], dtype=float)
    radial_segments = max(4, radial_segments)

    def add_quad(a: int, b: int, c: int, d: int) -> None:
        mesh.add_face(a, b, c)
        mesh.add_face(a, c, d)

    blade_total = max(1, blade_count)
    for blade_index in range(blade_total):
        angle = 0.42 * direction + blade_index * 2.0 * math.pi / blade_total
        radial = np.array([0.0, math.cos(angle), math.sin(angle)])
        tangent = np.array([0.0, -math.sin(angle), math.cos(angle)])
        station_vertices: list[tuple[int, int, int, int]] = []

        for idx, u in enumerate(np.linspace(0.0, 1.0, radial_segments + 1)):
            smooth = (1.0 - math.cos(math.pi * u)) / 2.0
            r = root_radius + (radius - root_radius) * smooth
            chord_shape = 0.62 + 0.38 * math.sin(math.pi * u) ** 0.75
            taper = 1.0 - 0.18 * u
            half_chord = 0.5 * max_full_chord * chord_shape * taper
            pitch_offset = direction * (u - 0.18) * 2.8
            centerline = center + radial * r + x_axis * pitch_offset

            top_left = mesh.add_vertex(centerline - tangent * half_chord + x_axis * (blade_thickness / 2.0))
            top_right = mesh.add_vertex(centerline + tangent * half_chord + x_axis * (blade_thickness / 2.0))
            bottom_left = mesh.add_vertex(centerline - tangent * half_chord - x_axis * (blade_thickness / 2.0))
            bottom_right = mesh.add_vertex(centerline + tangent * half_chord - x_axis * (blade_thickness / 2.0))
            station_vertices.append((top_left, top_right, bottom_left, bottom_right))

            if idx == 0:
                add_quad(top_left, bottom_left, bottom_right, top_right)

        for idx in range(len(station_vertices) - 1):
            tl0, tr0, bl0, br0 = station_vertices[idx]
            tl1, tr1, bl1, br1 = station_vertices[idx + 1]
            add_quad(tl0, tl1, tr1, tr0)
            add_quad(bl0, br0, br1, bl1)
            add_quad(tl0, bl0, bl1, tl1)
            add_quad(tr0, tr1, br1, br0)

        tl, tr, bl, br = station_vertices[-1]
        add_quad(tl, tr, br, bl)

    mesh.metadata["representation"] = "solid two-blade propeller visualization without spinner caps"
    return mesh


def propeller_visual_mesh(
    name: str,
    x_center: float,
    center_y: float,
    center_z: float,
    diameter: float,
    hub_diameter: float,
    hub_height: float,
    blade_count: int,
    direction: int,
    chord_fraction: float,
    radial_segments: int,
    ring_segments: int,
) -> MeshData:
    hub = annular_cylinder_x_mesh(
        f"{name}_hub_ring",
        x_center - hub_height / 2.0,
        x_center + hub_height / 2.0,
        center_y,
        center_z,
        hub_diameter,
        hub_diameter * 0.58,
        ring_segments,
    )
    blades = propeller_blade_visual_mesh(
        f"{name}_blades",
        x_center,
        center_y,
        center_z,
        diameter,
        hub_diameter,
        blade_count,
        direction,
        chord_fraction,
        radial_segments,
    )
    combined = combine_meshes(name, [hub, blades])
    combined.metadata["representation"] = "hub plus blade propeller visualization without spinner caps"
    return combined


def project_top(points: np.ndarray) -> np.ndarray:
    return points[:, [0, 1]]


def project_side(points: np.ndarray) -> np.ndarray:
    return points[:, [0, 2]]


def project_front(points: np.ndarray) -> np.ndarray:
    return points[:, [1, 2]]
