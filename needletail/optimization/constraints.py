from __future__ import annotations

from dataclasses import asdict, dataclass
import itertools
import json
from pathlib import Path
from typing import Any

import yaml


@dataclass
class ConstraintCheck:
    name: str
    value: float
    limit: float
    margin: float
    message: str
    severity: str = "hard"

    @property
    def violated(self) -> bool:
        return self.severity == "hard" and self.margin > 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ConstraintSet:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.hard = payload.get("hard", {})
        self.packaging = payload.get("packaging", {})
        self.convergence = payload.get("convergence", {})

    @classmethod
    def from_yaml(cls, path: Path) -> "ConstraintSet":
        return cls(yaml.safe_load(path.read_text(encoding="utf-8")))

    def validate_geometry(self, cfg: dict[str, Any], output_dir: Path) -> dict[str, Any]:
        report_path = output_dir / "metadata" / "geometry_report.json"
        validation_path = output_dir / "metadata" / "validation_report.json"
        geometry_report = read_json(report_path)
        validation_report = read_json(validation_path)
        checks: list[ConstraintCheck] = []

        bounds = geometry_report.get("bounds", {})
        body_size = bounds.get("cfd_clean", {}).get("size", [0.0, 0.0, 0.0])
        prop_size = bounds.get("with_propellers", {}).get("size", body_size)
        checks.extend(
            [
                max_check("body_length_mm", float(body_size[0]), self.hard.get("maximum_body_length_mm")),
                max_check("body_width_mm", float(body_size[1]), self.hard.get("maximum_body_width_mm")),
                max_check("body_height_mm", float(body_size[2]), self.hard.get("maximum_body_height_mm")),
                max_check("total_propeller_envelope_width_mm", float(prop_size[1]), self.hard.get("maximum_total_propeller_envelope_width_mm")),
                max_check("total_propeller_envelope_height_mm", float(prop_size[2]), self.hard.get("maximum_total_propeller_envelope_height_mm")),
            ]
        )

        checks.extend(self._propeller_clearance_checks(cfg))
        checks.extend(self._structural_checks(cfg))
        checks.extend(self._packaging_checks(cfg))

        mesh_exports = validation_report.get("mesh_exports", {})
        wall_export = mesh_exports.get("needletail_cfd_clean.stl") or mesh_exports.get("needletail_cfd_clean") or {}
        wall_faces = int(wall_export.get("faces", 0))
        checks.append(min_check("wall_faces", float(wall_faces), self.hard.get("minimum_wall_faces")))

        validation_checks = validation_report.get("checks", {})
        checks.append(bool_check("openfoam_wall_exported", bool(validation_checks.get("openfoam_wall_surface_exported")), self.hard.get("require_openfoam_wall_exported", True)))
        checks.append(bool_check("propellers_excluded_from_wall", bool(validation_checks.get("openfoam_wall_excludes_propellers")), self.hard.get("require_propellers_excluded_from_wall", True)))
        if self.hard.get("require_mesh_boolean_union", False):
            checks.append(bool_check("mesh_boolean_union", bool(validation_checks.get("mesh_boolean_union_performed")), True))

        checks = [check for check in checks if check is not None]
        violations = [check for check in checks if check.violated]
        return {
            "feasible": not violations,
            "checks": [check.to_dict() for check in checks],
            "violations": [check.to_dict() for check in violations],
            "constraint_values": [float(check.margin) for check in checks],
        }

    def validate_openfoam_mesh(self, cells: int | None, wall_patch_faces: int | None) -> dict[str, Any]:
        checks = [
            min_check("mesh_cells", float(cells or 0), self.hard.get("minimum_mesh_cells")),
            min_check("wall_patch_faces", float(wall_patch_faces or 0), self.hard.get("minimum_wall_patch_faces")),
        ]
        checks = [check for check in checks if check is not None]
        violations = [check for check in checks if check.violated]
        return {
            "feasible": not violations,
            "checks": [check.to_dict() for check in checks],
            "violations": [check.to_dict() for check in violations],
            "constraint_values": [float(check.margin) for check in checks],
        }

    def _propeller_clearance_checks(self, cfg: dict[str, Any]) -> list[ConstraintCheck]:
        motor = cfg["motor"]
        prop = cfg["propeller"]
        pods = cfg["pods"]

        mount_x = float(motor["mounting_face_x_mm"])
        bell_length = float(motor["bell_length_mm"])
        fairing_length = float(motor.get("front_fairing_length_mm", 0.0)) if motor.get("front_fairing_enabled", False) else 0.0
        fairing_tip_x = mount_x + bell_length + fairing_length
        prop_x = float(motor["propeller_mount_x_mm"])
        pod_nose_x = float(pods["center_x_mm"]) + float(pods["length_mm"]) / 2.0
        prop_radius = float(prop["diameter_mm"]) / 2.0
        span = float(pods["span_position_mm"])
        centers_yz = [(span, 0.0), (0.0, span), (-span, 0.0), (0.0, -span)]
        prop_clearances = [
            ((ay - by) ** 2 + (az - bz) ** 2) ** 0.5 - 2.0 * prop_radius
            for (ay, az), (by, bz) in itertools.combinations(centers_yz, 2)
        ]

        return [
            min_check(
                "fairing_to_propeller_plane_clearance_mm",
                prop_x - fairing_tip_x,
                self.hard.get("minimum_fairing_to_propeller_plane_clearance_mm"),
            ),
            min_check(
                "propeller_plane_to_pod_nose_clearance_mm",
                prop_x - pod_nose_x,
                self.hard.get("minimum_propeller_plane_to_pod_nose_clearance_mm"),
            ),
            min_check(
                "propeller_to_propeller_clearance_mm",
                min(prop_clearances) if prop_clearances else 0.0,
                self.hard.get("minimum_propeller_to_propeller_clearance_mm"),
            ),
        ]

    def _structural_checks(self, cfg: dict[str, Any]) -> list[ConstraintCheck]:
        wings = cfg["wings"]
        min_thickness = min(local_wing_thicknesses_mm(cfg, resolve_wing_config(wings, "horizontal_wing")))
        vertical_cfg = resolve_wing_config(wings, "vertical_wing")
        min_thickness = min(min_thickness, min(local_wing_thicknesses_mm(cfg, vertical_cfg)))
        horizontal = resolve_wing_config(wings, "horizontal_wing")
        min_tip_chord = float(horizontal["tip_chord_mm"]) * min(float(station.get("chord_factor", 1.0)) for station in horizontal["stations"])
        pods = cfg["pods"]

        return [
            min_check("wing_local_thickness_mm", min_thickness, self.hard.get("minimum_wing_local_thickness_mm")),
            min_check("tip_chord_mm", min_tip_chord, self.hard.get("minimum_tip_chord_mm")),
            min_check("pod_max_diameter_mm", float(pods["max_diameter_mm"]), self.hard.get("minimum_pod_max_diameter_mm")),
            min_check("pod_nose_diameter_mm", float(pods["nose_diameter_mm"]), self.hard.get("minimum_pod_nose_diameter_mm")),
        ]

    def _packaging_checks(self, cfg: dict[str, Any]) -> list[ConstraintCheck]:
        checks: list[ConstraintCheck] = []
        for volume in self.packaging.get("fuselage_volumes", []):
            fraction_range = volume.get("fraction_range", [0.0, 1.0])
            width, height = min_fuselage_dimensions_in_range(cfg, float(fraction_range[0]), float(fraction_range[1]))
            clearance = float(volume.get("clearance_mm", 0.0))
            required_width = float(volume["required_width_mm"]) + 2.0 * clearance
            required_height = float(volume["required_height_mm"]) + 2.0 * clearance
            name = str(volume.get("name", "volume"))
            checks.append(min_check(f"packaging_{name}_width_mm", width, required_width))
            checks.append(min_check(f"packaging_{name}_height_mm", height, required_height))
        return checks


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def max_check(name: str, value: float, limit: Any) -> ConstraintCheck:
    if limit is None:
        return ConstraintCheck(name, value, value, -1.0, "disabled", severity="soft")
    limit_f = float(limit)
    return ConstraintCheck(name, value, limit_f, value - limit_f, f"{name} must be <= {limit_f:g}")


def min_check(name: str, value: float, limit: Any) -> ConstraintCheck:
    if limit is None:
        return ConstraintCheck(name, value, value, -1.0, "disabled", severity="soft")
    limit_f = float(limit)
    return ConstraintCheck(name, value, limit_f, limit_f - value, f"{name} must be >= {limit_f:g}")


def bool_check(name: str, value: bool, required: Any) -> ConstraintCheck:
    if not required:
        return ConstraintCheck(name, float(value), 1.0, -1.0, "disabled", severity="soft")
    margin = -1.0 if value else 1.0
    return ConstraintCheck(name, float(value), 1.0, margin, f"{name} must be true")


def resolve_wing_config(wings: dict[str, Any], name: str) -> dict[str, Any]:
    cfg = dict(wings[name])
    inherited = cfg.pop("inherit", None)
    if inherited:
        base = resolve_wing_config(wings, str(inherited))
        base.update(cfg)
        return base
    return cfg


def local_wing_thicknesses_mm(root_cfg: dict[str, Any], wing_cfg: dict[str, Any]) -> list[float]:
    thickness_ratio = naca_thickness_ratio(str(wing_cfg.get("airfoil", root_cfg["airfoil"]["code"])))
    root_chord = float(wing_cfg["root_chord_mm"])
    tip_chord = float(wing_cfg["tip_chord_mm"])
    thickness_scale = float(wing_cfg["thickness_scale"])
    values = []
    for station in wing_cfg["stations"]:
        fraction = float(station["fraction"])
        chord = (root_chord + (tip_chord - root_chord) * fraction) * float(station.get("chord_factor", 1.0))
        values.append(chord * thickness_ratio * thickness_scale * float(station.get("thickness_factor", 1.0)))
    return values


def naca_thickness_ratio(code: str) -> float:
    text = code.strip().upper().replace("NACA", "").replace(" ", "").zfill(4)
    if len(text) < 2 or not text[-2:].isdigit():
        raise ValueError(f"Cannot infer NACA thickness ratio from {code!r}")
    return int(text[-2:]) / 100.0


def min_fuselage_dimensions_in_range(cfg: dict[str, Any], start: float, end: float) -> tuple[float, float]:
    fuselage = cfg["fuselage"]
    stations = sorted(fuselage.get("explicit_stations", []), key=lambda item: float(item["fraction"]))
    if not stations:
        return float(fuselage["max_width_mm"]), float(fuselage["max_height_mm"])

    fractions = [float(station["fraction"]) for station in stations]
    widths = [float(station["width_mm"]) for station in stations]
    heights = [float(station["height_mm"]) for station in stations]
    sample_count = 9
    samples = [start + (end - start) * idx / (sample_count - 1) for idx in range(sample_count)]
    sampled_widths = [interp(samples_i, fractions, widths) for samples_i in samples]
    sampled_heights = [interp(samples_i, fractions, heights) for samples_i in samples]
    return min(sampled_widths), min(sampled_heights)


def interp(x: float, xs: list[float], ys: list[float]) -> float:
    if x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    for idx in range(len(xs) - 1):
        if xs[idx] <= x <= xs[idx + 1]:
            span = xs[idx + 1] - xs[idx]
            alpha = 0.0 if span == 0 else (x - xs[idx]) / span
            return ys[idx] * (1.0 - alpha) + ys[idx + 1] * alpha
    return ys[-1]
