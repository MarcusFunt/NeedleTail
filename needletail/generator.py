from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from .exporters import clean_float, ensure_dir, write_ascii_stl, write_dxf, write_json, write_preview_png, write_scad_mesh, write_stl, write_svg_loop
from .geometry import (
    MeshData,
    airfoil_loop_to_world,
    combine_meshes,
    disc_x_mesh,
    loft_mesh,
    motor_envelope_mesh,
    naca4_loop,
    project_front,
    project_side,
    project_top,
    propeller_visual_mesh,
    resample_closed_loop,
    superellipse_loop_2d,
)


ARM_ORDER = [
    ("horizontal_right", "horizontal_wing", "Y", 1),
    ("vertical_up", "vertical_wing", "Z", 1),
    ("horizontal_left", "horizontal_wing", "Y", -1),
    ("vertical_down", "vertical_wing", "Z", -1),
]


class NeedleTailGenerator:
    def __init__(self, config_path: Path, quality_override: str | None = None) -> None:
        self.project_root = Path(__file__).resolve().parents[1]
        self.config_path = config_path.resolve()
        self.cfg = self.load_config(self.config_path)
        if quality_override:
            self.cfg["quality"] = quality_override
        self.quality_name = self.cfg.get("quality", "preview")
        self.quality = self.cfg["quality_levels"][self.quality_name]
        self.loop_count = int(self.quality["section_loop_points"])
        self.output_dir = self.resolve_path(self.cfg.get("output_dir", "generated"))
        self.generated_files: list[str] = []
        self.dxf_loops: list[tuple[str, np.ndarray]] = []
        self.profile_exports: dict[str, str] = {}
        self.component_stats: dict[str, dict] = {}
        self.motor_positions: list[dict[str, Any]] = []
        self.propeller_positions: list[dict[str, Any]] = []
        self.openfoam_exports: dict[str, Any] = {}
        self.boolean_union_performed = False
        self.boolean_union_error: str | None = None

        airfoil_cfg = self.cfg["airfoil"]
        raw_airfoil = naca4_loop(airfoil_cfg["code"], max(32, self.loop_count // 2), airfoil_cfg["trailing_edge"])
        self.airfoil_loop = resample_closed_loop(raw_airfoil, self.loop_count)

    @staticmethod
    def load_config(path: Path) -> dict:
        with path.open("r", encoding="utf-8") as handle:
            return yaml.safe_load(handle)

    def resolve_path(self, path_text: str | Path) -> Path:
        path = Path(path_text)
        if path.is_absolute():
            return path
        return self.project_root / path

    def run(self) -> None:
        self.clean_generated_dirs()

        fuselage = self.build_fuselage()
        wings, wing_blends = self.build_wings_and_blends()
        pods = self.build_pods()
        motors = self.build_motor_envelopes()
        propellers = self.build_propeller_visuals()

        outer = combine_meshes("needletail_outer_mold_line", [fuselage, wings, wing_blends, pods])
        cfd_components = [fuselage, wings, wing_blends, pods]
        if self.cfg.get("openfoam", {}).get("include_motors_in_wall", True):
            cfd_components.append(motors)
        cfd_fallback = combine_meshes("needletail_cfd_wall_component_fallback", cfd_components)
        cfd_clean = self.build_cfd_boolean_union(cfd_components) or cfd_fallback
        with_motors = cfd_clean if self.cfg.get("openfoam", {}).get("include_motors_in_wall", True) else combine_meshes("needletail_with_motors", [cfd_clean, motors])
        with_propellers = combine_meshes("needletail_with_propellers", [with_motors, propellers])

        self.export_profiles(fuselage, pods, wings)
        self.export_scad(fuselage, wings, wing_blends, pods, motors)
        self.export_meshes(outer, cfd_clean, with_motors, with_propellers)
        self.export_previews(with_propellers)
        self.export_openfoam(cfd_clean)
        self.export_metadata(outer, cfd_clean, with_motors, with_propellers)

    def clean_generated_dirs(self) -> None:
        for subdir in ["profiles", "scad", "mesh", "cad", "metadata", "preview", "motor"]:
            ensure_dir(self.output_dir / subdir)

    def wing_config(self, name: str) -> dict:
        wings_cfg = self.cfg["wings"]
        cfg = deepcopy(wings_cfg[name])
        inherited = cfg.pop("inherit", None)
        if inherited:
            base = self.wing_config(inherited)
            base.update(cfg)
            return base
        return cfg

    def interpolated_wing_stations(self, cfg: dict) -> list[dict[str, float]]:
        raw_stations = cfg["stations"]
        target_count = int(self.quality.get("wing_stations", len(raw_stations)))
        if target_count <= len(raw_stations):
            return raw_stations

        raw_fraction = np.array([float(station["fraction"]) for station in raw_stations], dtype=float)
        keys = sorted({key for station in raw_stations for key in station if key != "fraction"})
        interpolated = []
        for idx in range(target_count):
            u = idx / (target_count - 1)
            fraction = (1.0 - np.cos(np.pi * u)) / 2.0
            station: dict[str, float] = {"fraction": float(fraction)}
            for key in keys:
                values = np.array([float(item.get(key, 1.0)) for item in raw_stations], dtype=float)
                station[key] = float(np.interp(fraction, raw_fraction, values))
            interpolated.append(station)
        return interpolated

    def build_fuselage(self) -> MeshData:
        cfg = self.cfg["fuselage"]
        n = int(self.quality["fuselage_stations"])
        count = self.loop_count
        length = float(cfg["length_mm"])
        x_tail = -length / 2.0
        x_nose = length / 2.0
        max_fraction = float(cfg["max_section_fraction_from_tail"])
        tail_power = float(cfg["tail_power"])
        nose_power = float(cfg["nose_power"])
        max_width = float(cfg["max_width_mm"])
        max_height = float(cfg["max_height_mm"])
        tail_cutoff = float(cfg["tail_cutoff_diameter_mm"])
        nose_tip = float(cfg["nose_tip_diameter_mm"])
        exponent = float(cfg["superellipse_exponent"])
        y_offset = float(cfg["horizontal_offset_mm"])
        z_offset = float(cfg["vertical_offset_mm"])
        explicit_stations = cfg.get("explicit_stations") or []
        explicit_fraction = np.array([float(station["fraction"]) for station in explicit_stations], dtype=float)
        explicit_width = np.array([float(station["width_mm"]) for station in explicit_stations], dtype=float)
        explicit_height = np.array([float(station["height_mm"]) for station in explicit_stations], dtype=float)

        loops: list[np.ndarray] = []
        for idx in range(n):
            u = idx / (n - 1)
            t = (1.0 - np.cos(np.pi * u)) / 2.0
            x = x_tail + length * t
            if len(explicit_stations) >= 2:
                width = float(np.interp(t, explicit_fraction, explicit_width))
                height = float(np.interp(t, explicit_fraction, explicit_height))
            else:
                if t <= max_fraction:
                    local = 0.0 if max_fraction <= 0 else t / max_fraction
                    scale = np.sin(local * np.pi / 2.0) ** tail_power
                    end_d = tail_cutoff
                else:
                    local = 0.0 if max_fraction >= 1 else (1.0 - t) / (1.0 - max_fraction)
                    scale = np.sin(local * np.pi / 2.0) ** nose_power
                    end_d = nose_tip
                width = max(end_d, max_width * float(scale))
                height = max(end_d, max_height * float(scale))
            section = superellipse_loop_2d(width / 2.0, height / 2.0, exponent, count)
            loop = np.column_stack([np.full(count, x), section[:, 0] + y_offset, section[:, 1] + z_offset])
            loops.append(loop)

            profile_name = f"fuselage_station_{idx:03d}"
            self.dxf_loops.append((profile_name, section))
            write_svg_loop(self.output_dir / "profiles" / f"{profile_name}.svg", section, profile_name)
            self.generated_files.append(str(self.output_dir / "profiles" / f"{profile_name}.svg"))

        mesh = loft_mesh("fuselage", loops, cap_start=True, cap_end=True)
        mesh.metadata["stations"] = n
        mesh.metadata["section_loop_points"] = count
        return mesh

    def build_wings_and_blends(self) -> tuple[MeshData, MeshData]:
        wing_meshes: list[MeshData] = []
        blend_meshes: list[MeshData] = []

        for label, cfg_name, axis_name, sign in ARM_ORDER:
            cfg = self.wing_config(cfg_name)
            arm_mesh, end_loop, root_section, tip_section = self.build_wing_arm(label, cfg, axis_name, sign)
            blend = self.build_wing_pod_blend(label, cfg, axis_name, sign, end_loop)
            wing_meshes.append(arm_mesh)
            blend_meshes.append(blend)

            if sign == 1:
                write_svg_loop(self.output_dir / "profiles" / f"{cfg_name}_root.svg", root_section, f"{cfg_name} root section")
                write_svg_loop(self.output_dir / "profiles" / f"{cfg_name}_tip.svg", tip_section, f"{cfg_name} tip section")
                self.generated_files.extend(
                    [
                        str(self.output_dir / "profiles" / f"{cfg_name}_root.svg"),
                        str(self.output_dir / "profiles" / f"{cfg_name}_tip.svg"),
                    ]
                )
                self.dxf_loops.append((f"{cfg_name}_root", root_section))
                self.dxf_loops.append((f"{cfg_name}_tip", tip_section))

        return combine_meshes("wings", wing_meshes), combine_meshes("wing_pod_blends", blend_meshes)

    def build_wing_arm(
        self,
        label: str,
        cfg: dict,
        axis_name: str,
        sign: int,
    ) -> tuple[MeshData, np.ndarray, np.ndarray, np.ndarray]:
        airfoil_code = cfg.get("airfoil", self.cfg["airfoil"]["code"])
        if airfoil_code != self.cfg["airfoil"]["code"]:
            raw_loop = naca4_loop(airfoil_code, max(32, self.loop_count // 2), self.cfg["airfoil"]["trailing_edge"])
            airfoil_loop = resample_closed_loop(raw_loop, self.loop_count)
        else:
            airfoil_loop = self.airfoil_loop

        chord_reference = float(self.cfg["airfoil"]["chord_reference"])
        te_thickness = float(self.cfg["airfoil"]["trailing_edge_thickness_mm"])
        root_span = float(cfg["body_junction_span_mm"])
        tip_span = float(cfg["pod_blend_start_span_mm"])
        root_chord = float(cfg["root_chord_mm"])
        tip_chord = float(cfg["tip_chord_mm"])
        center_x = float(cfg["center_x_mm"])
        sweep_tip = float(cfg["sweep_tip_mm"])
        incidence = float(cfg["incidence_deg"])
        twist_tip = float(cfg["twist_tip_deg"])
        thickness_scale = float(cfg["thickness_scale"])
        centerline_offset = float(cfg["centerline_offset_mm"])

        if axis_name == "Y":
            span_axis = np.array([0.0, float(sign), 0.0])
            thickness_axis = np.array([0.0, 0.0, 1.0])
            offset_axis = thickness_axis
        else:
            span_axis = np.array([0.0, 0.0, float(sign)])
            thickness_axis = np.array([0.0, 1.0, 0.0])
            offset_axis = thickness_axis

        loops: list[np.ndarray] = []
        root_section_2d: np.ndarray | None = None
        tip_section_2d: np.ndarray | None = None

        stations = self.interpolated_wing_stations(cfg)
        for idx, station in enumerate(stations):
            fraction = float(station["fraction"])
            span = root_span + (tip_span - root_span) * fraction
            base_chord = root_chord + (tip_chord - root_chord) * fraction
            chord = base_chord * float(station.get("chord_factor", 1.0))
            local_thickness = thickness_scale * float(station.get("thickness_factor", 1.0))
            sweep = sweep_tip * float(station.get("sweep_factor", fraction))
            local_incidence = incidence + twist_tip * fraction
            center = (
                np.array([center_x + sweep, 0.0, 0.0])
                + span_axis * span
                + offset_axis * centerline_offset
            )
            loop = airfoil_loop_to_world(
                airfoil_loop,
                center,
                chord,
                chord_reference,
                local_thickness,
                span_axis,
                thickness_axis,
                local_incidence,
                te_thickness,
            )
            loops.append(loop)

            section_2d = self.section_projection(loop, axis_name)
            if idx == 0:
                root_section_2d = section_2d
            if idx == len(stations) - 1:
                tip_section_2d = section_2d

        mesh = loft_mesh(label, loops, cap_start=True, cap_end=True)
        mesh.metadata["axis"] = axis_name
        mesh.metadata["sign"] = sign
        mesh.metadata["stations"] = len(stations)
        return mesh, loops[-1], root_section_2d, tip_section_2d  # type: ignore[return-value]

    @staticmethod
    def section_projection(loop: np.ndarray, axis_name: str) -> np.ndarray:
        if axis_name == "Y":
            return loop[:, [0, 2]]
        return loop[:, [0, 1]]

    def build_wing_pod_blend(
        self,
        label: str,
        wing_cfg: dict,
        axis_name: str,
        sign: int,
        wing_loop: np.ndarray,
    ) -> MeshData:
        pod_loop = self.pod_side_loop(axis_name, sign)
        loops = []
        station_count = int(self.quality.get("wing_blend_stations", 4))
        for alpha in np.linspace(0.0, 1.0, max(4, station_count)):
            smooth = (1.0 - np.cos(np.pi * alpha)) / 2.0
            loops.append(wing_loop * (1.0 - smooth) + pod_loop * smooth)
        mesh = loft_mesh(f"{label}_wing_pod_blend", loops, cap_start=True, cap_end=True)
        mesh.metadata["method"] = "airfoil-to-pod-loop morph"
        mesh.metadata["stations"] = len(loops)
        return mesh

    def pod_side_loop(self, axis_name: str, sign: int) -> np.ndarray:
        cfg = self.cfg["pods"]
        center_x = float(cfg["center_x_mm"])
        center_span = float(cfg["span_position_mm"])
        radius = float(cfg["max_diameter_mm"]) / 2.0
        half_length = float(cfg["length_mm"]) * 0.42
        exponent = float(cfg["superellipse_exponent"])
        side_offset = radius * 0.18
        section = superellipse_loop_2d(half_length, radius * 0.92, exponent, self.loop_count)
        if axis_name == "Y":
            y = sign * (center_span - side_offset)
            return np.column_stack([section[:, 0] + center_x, np.full(self.loop_count, y), section[:, 1]])
        z = sign * (center_span - side_offset)
        return np.column_stack([section[:, 0] + center_x, section[:, 1], np.full(self.loop_count, z)])

    def build_pods(self) -> MeshData:
        pod_meshes: list[MeshData] = []
        cfg = self.cfg["pods"]
        n = int(self.quality["pod_stations"])
        count = self.loop_count
        center_x = float(cfg["center_x_mm"])
        length = float(cfg["length_mm"])
        x0 = center_x - length / 2.0
        max_fraction = float(cfg["max_diameter_fraction_from_tail"])
        max_d = float(cfg["max_diameter_mm"])
        tail_d = float(cfg["tail_diameter_mm"])
        nose_d = float(cfg["nose_diameter_mm"])
        exponent = float(cfg["superellipse_exponent"])

        for label, _, axis_name, sign in ARM_ORDER:
            center_y, center_z = self.pod_center(axis_name, sign)
            loops = []
            for idx in range(n):
                u = idx / (n - 1)
                t = (1.0 - np.cos(np.pi * u)) / 2.0
                x = x0 + length * t
                if t <= max_fraction:
                    local = 0.0 if max_fraction <= 0 else t / max_fraction
                    diameter = tail_d + (max_d - tail_d) * float(np.sin(local * np.pi / 2.0) ** 1.2)
                else:
                    local = 0.0 if max_fraction >= 1 else (1.0 - t) / (1.0 - max_fraction)
                    diameter = nose_d + (max_d - nose_d) * float(np.sin(local * np.pi / 2.0) ** 1.4)
                section = superellipse_loop_2d(diameter / 2.0, diameter / 2.0, exponent, count)
                loops.append(np.column_stack([np.full(count, x), section[:, 0] + center_y, section[:, 1] + center_z]))

                if label == "horizontal_right":
                    profile_name = f"pod_station_{idx:03d}"
                    write_svg_loop(self.output_dir / "profiles" / f"{profile_name}.svg", section, profile_name)
                    self.generated_files.append(str(self.output_dir / "profiles" / f"{profile_name}.svg"))
                    self.dxf_loops.append((profile_name, section))

            pod_meshes.append(loft_mesh(f"{label}_pod", loops, cap_start=True, cap_end=True))

        return combine_meshes("pods", pod_meshes)

    def pod_center(self, axis_name: str, sign: int) -> tuple[float, float]:
        span = float(self.cfg["pods"]["span_position_mm"])
        if axis_name == "Y":
            return sign * span, 0.0
        return 0.0, sign * span

    def build_motor_envelopes(self) -> MeshData:
        cfg = self.cfg["motor"]
        segments = int(self.quality["motor_segments"])
        motor_meshes: list[MeshData] = []
        self.motor_positions.clear()

        for label, _, axis_name, sign in ARM_ORDER:
            center_y, center_z = self.pod_center(axis_name, sign)
            mesh = motor_envelope_mesh(
                f"{label}_motor_envelope",
                float(cfg["mounting_face_x_mm"]),
                center_y,
                center_z,
                float(cfg["bell_diameter_mm"]),
                float(cfg["bell_length_mm"]),
                float(cfg["shaft_diameter_mm"]),
                float(cfg["shaft_length_mm"]),
                segments,
                float(cfg.get("front_fairing_length_mm", 0.0)) if cfg.get("front_fairing_enabled", False) else 0.0,
                float(cfg.get("front_fairing_tip_diameter_mm", cfg.get("shaft_diameter_mm", 0.0))) if cfg.get("front_fairing_enabled", False) else 0.0,
                float(cfg.get("front_fairing_profile_power", 1.0)),
                int(cfg.get("front_fairing_stations", 9)),
            )
            motor_meshes.append(mesh)
            self.motor_positions.append(
                {
                    "label": label,
                    "axis": "+X",
                    "mounting_face_position_mm": [float(cfg["mounting_face_x_mm"]), center_y, center_z],
                    "centerline_yz_mm": [center_y, center_z],
                }
            )

        return combine_meshes("motor_envelopes", motor_meshes)

    def build_propeller_visuals(self) -> MeshData:
        cfg = self.cfg["propeller"]
        motor_cfg = self.cfg["motor"]
        segments = int(self.quality["motor_segments"])
        propeller_meshes: list[MeshData] = []
        self.propeller_positions.clear()

        if not cfg.get("enabled", True):
            return MeshData("propellers_disabled")

        for label, _, axis_name, sign in ARM_ORDER:
            center_y, center_z = self.pod_center(axis_name, sign)
            x = float(motor_cfg["propeller_mount_x_mm"])
            direction = int(cfg["rotation_pattern"][label])
            if cfg.get("disc_visualization_enabled", False):
                propeller_meshes.append(
                    disc_x_mesh(
                        f"{label}_propeller_disc",
                        x,
                        center_y,
                        center_z,
                        float(cfg["diameter_mm"]),
                        0.55,
                        segments,
                    )
                )
            else:
                radial_segments = int(cfg["cfd_slices"] if self.quality_name == "cfd" else cfg["preview_slices"])
                propeller_meshes.append(
                    propeller_visual_mesh(
                        f"{label}_propeller_visual",
                        x,
                        center_y,
                        center_z,
                        float(cfg["diameter_mm"]),
                        float(cfg["hub_diameter_mm"]),
                        float(cfg["hub_height_mm"]),
                        int(cfg["blades"]),
                        direction,
                        float(cfg["chord_fraction"]),
                        radial_segments,
                        segments,
                    )
                )
            self.propeller_positions.append(
                {
                    "label": label,
                    "position_mm": [x, center_y, center_z],
                    "diameter_mm": float(cfg["diameter_mm"]),
                    "blades": int(cfg["blades"]),
                    "direction": direction,
                }
            )

        return combine_meshes("propeller_visuals", propeller_meshes)

    def build_cfd_boolean_union(self, components: list[MeshData]) -> MeshData | None:
        try:
            import trimesh
            import manifold3d  # noqa: F401
        except ImportError as exc:
            self.boolean_union_error = f"Manifold3D boolean backend unavailable: {exc}"
            return None

        try:
            meshes = [component.to_trimesh() for component in components]
            union = trimesh.boolean.union(meshes, engine="manifold")
        except Exception as exc:  # noqa: BLE001
            self.boolean_union_error = f"Manifold3D union failed: {type(exc).__name__}: {exc}"
            return None

        if union is None or len(union.faces) == 0:
            self.boolean_union_error = "Manifold3D union returned an empty mesh"
            return None

        union.remove_unreferenced_vertices()
        union.fix_normals()
        self.boolean_union_performed = bool(union.is_watertight)
        if not self.boolean_union_performed:
            self.boolean_union_error = "Manifold3D union completed but the result is not watertight"
        return MeshData.from_trimesh("needletail_cfd_clean_boolean_union", union)

    def export_profiles(self, fuselage: MeshData, pods: MeshData, wings: MeshData) -> None:
        normalized = self.airfoil_loop.copy()
        write_svg_loop(self.output_dir / "profiles" / "wing_normalized.svg", normalized, "normalized NACA airfoil")
        self.generated_files.append(str(self.output_dir / "profiles" / "wing_normalized.svg"))
        self.dxf_loops.append(("wing_normalized", normalized))

        self.export_outline("aircraft_top_outline.svg", project_top, [fuselage, pods, wings])
        self.export_outline("aircraft_side_outline.svg", project_side, [fuselage, pods, wings])
        self.export_outline("aircraft_front_outline.svg", project_front, [fuselage, pods, wings])

        prop_cfg = self.cfg["propeller"]
        disc = superellipse_loop_2d(float(prop_cfg["diameter_mm"]) / 2.0, float(prop_cfg["diameter_mm"]) / 2.0, 2.0, self.loop_count)
        write_svg_loop(self.output_dir / "profiles" / "propeller_reference_disc.svg", disc, "propeller reference disc")
        self.generated_files.append(str(self.output_dir / "profiles" / "propeller_reference_disc.svg"))
        self.dxf_loops.append(("propeller_reference_disc", disc))

        motor_cfg = self.cfg["motor"]
        mount = superellipse_loop_2d(float(motor_cfg["overall_diameter_mm"]) / 2.0, float(motor_cfg["overall_diameter_mm"]) / 2.0, 2.0, self.loop_count)
        write_svg_loop(self.output_dir / "profiles" / "motor_mounting_face_projection.svg", mount, "motor mounting face projection")
        self.generated_files.append(str(self.output_dir / "profiles" / "motor_mounting_face_projection.svg"))
        self.dxf_loops.append(("motor_mounting_face_projection", mount))

        dxf_path = self.output_dir / "cad" / "section_sketches.dxf"
        write_dxf(dxf_path, self.dxf_loops)
        self.generated_files.append(str(dxf_path))

    def export_outline(self, filename: str, projector, meshes: list[MeshData]) -> None:
        combined = combine_meshes(filename.removesuffix(".svg"), meshes)
        points = np.array(combined.vertices, dtype=float)
        projected = projector(points)
        min_xy = projected.min(axis=0)
        max_xy = projected.max(axis=0)
        outline = np.array(
            [
                [min_xy[0], min_xy[1]],
                [max_xy[0], min_xy[1]],
                [max_xy[0], max_xy[1]],
                [min_xy[0], max_xy[1]],
            ]
        )
        path = self.output_dir / "profiles" / filename
        write_svg_loop(path, outline, filename.removesuffix(".svg"))
        self.generated_files.append(str(path))

    def export_scad(self, fuselage: MeshData, wings: MeshData, wing_blends: MeshData, pods: MeshData, motors: MeshData) -> None:
        scad_dir = self.output_dir / "scad"
        write_scad_mesh(scad_dir / "fuselage_mesh_generated.scad", "needletail_fuselage", "needletail_fuselage", fuselage)
        write_scad_mesh(scad_dir / "wing_mesh_generated.scad", "needletail_wings", "needletail_wings", combine_meshes("wings_and_blends", [wings, wing_blends]))
        write_scad_mesh(scad_dir / "pod_mesh_generated.scad", "needletail_pods", "needletail_pods", pods)
        write_scad_mesh(scad_dir / "motor_envelope_generated.scad", "needletail_motor_envelopes", "needletail_motor_envelopes", motors)

        for filename in [
            "fuselage_mesh_generated.scad",
            "wing_mesh_generated.scad",
            "pod_mesh_generated.scad",
            "motor_envelope_generated.scad",
        ]:
            self.generated_files.append(str(scad_dir / filename))

        self.write_parameters_scad(scad_dir / "parameters_generated.scad")
        self.write_assembly_scad(scad_dir / "assembly_generated.scad")
        self.generated_files.extend([str(scad_dir / "parameters_generated.scad"), str(scad_dir / "assembly_generated.scad")])

    def write_parameters_scad(self, path: Path) -> None:
        prop_cfg = self.cfg["propeller"]
        motor_cfg = self.cfg["motor"]
        pos_lines = ",\n".join(
            "  [" + ", ".join(clean_float(v) for v in item["position_mm"]) + "]" for item in self.propeller_positions
        )
        dir_lines = ", ".join(str(item["direction"]) for item in self.propeller_positions)
        motor_pos_lines = ",\n".join(
            "  [" + ", ".join(clean_float(v) for v in item["mounting_face_position_mm"]) + "]" for item in self.motor_positions
        )
        text = f"""// Generated NeedleTail assembly parameters.
needletail_units = "mm";
needletail_quality = "{self.quality_name}";

needletail_motor_mode = "{self.cfg["motor"]["mode"]}";
needletail_motor_step_source = "{self.cfg["motor"]["authoritative_step"]}";
needletail_motor_reference_stl = "../../generated/motor/motor_reference.stl";
needletail_motor_mounting_face_positions = [
{motor_pos_lines}
];

needletail_propeller_positions = [
{pos_lines}
];
needletail_propeller_directions = [{dir_lines}];
needletail_propeller_diameter = {clean_float(float(prop_cfg["diameter_mm"]))};
needletail_propeller_pitch = {clean_float(float(prop_cfg["pitch_mm_per_rev"]))};
needletail_propeller_blades = {int(prop_cfg["blades"])};
needletail_propeller_hub_diameter = {clean_float(float(prop_cfg["hub_diameter_mm"]))};
needletail_propeller_hub_height = {clean_float(float(prop_cfg["hub_height_mm"]))};
needletail_propeller_chord_fraction = {clean_float(float(prop_cfg["chord_fraction"]))};
needletail_propeller_ellipse_length_fraction = {clean_float(float(prop_cfg["ellipse_length_fraction"]))};
needletail_propeller_root_naca = {int(prop_cfg["root_naca"])};
needletail_propeller_mid_naca = {int(prop_cfg["mid_naca"])};
needletail_propeller_tip_naca = {int(prop_cfg["tip_naca"])};
needletail_propeller_te_thickness = {clean_float(float(prop_cfg["trailing_edge_thickness_mm"]))};
needletail_propeller_preview_slices = {int(prop_cfg["preview_slices"])};
needletail_propeller_cfd_slices = {int(prop_cfg["cfd_slices"])};

needletail_future_split_enabled = false;
needletail_future_split_plane_height = {clean_float(float(self.cfg["future_split"]["plane_height_mm"]))};
needletail_future_split_plane_pitch = {clean_float(float(self.cfg["future_split"]["plane_pitch_deg"]))};
needletail_motor_overall_diameter = {clean_float(float(motor_cfg["overall_diameter_mm"]))};
needletail_motor_overall_length = {clean_float(float(motor_cfg["overall_length_mm"]))};
"""
        path.write_text(text, encoding="utf-8")

    def write_assembly_scad(self, path: Path) -> None:
        text = """// Generated NeedleTail OpenSCAD assembly.
// Open generated/scad/assembly_generated.scad or scad/NeedleTail.scad in OpenSCAD.
include <parameters_generated.scad>
include <fuselage_mesh_generated.scad>
include <wing_mesh_generated.scad>
include <pod_mesh_generated.scad>
include <motor_envelope_generated.scad>
use <../../scad/needletail_propeller_adapter.scad>

show_axes = false;
show_motors = true;
show_propeller_discs = false;
show_generated_propellers = true;
propeller_preview = true;

module needletail_axes(len=70) {
  color("red") rotate([0, 90, 0]) cylinder(h=len, d=0.8, center=false);
  color("green") rotate([-90, 0, 0]) cylinder(h=len, d=0.8, center=false);
  color("blue") cylinder(h=len, d=0.8, center=false);
}

module needletail_outer_mold_line() {
  union() {
    color("#686b63") needletail_fuselage();
    color("#5d6159") needletail_wings();
    color("#656860") needletail_pods();
  }
}

module needletail_propeller_disc(pos, diameter) {
  translate(pos)
    color([0.2, 0.55, 1.0, 0.18])
      rotate([0, 90, 0])
        cylinder(h=0.55, d=diameter, center=true, $fn=96);
}

module needletail_generated_propeller(pos, direction) {
  translate(pos)
    rotate([0, 90, 0])
      color([0.24, 0.86, 0.34, 0.52])
        needletail_propeller(
          blades=needletail_propeller_blades,
          diameter=needletail_propeller_diameter,
          direction=direction,
          hub_diameter=needletail_propeller_hub_diameter,
          hub_height=needletail_propeller_hub_height,
          pitch=needletail_propeller_pitch,
          chord_fraction=needletail_propeller_chord_fraction,
          ellipse_length_fraction=needletail_propeller_ellipse_length_fraction,
          naca_root=needletail_propeller_root_naca,
          naca_mid=needletail_propeller_mid_naca,
          naca_tip=needletail_propeller_tip_naca,
          trailing_edge_thickness=needletail_propeller_te_thickness,
          preview=propeller_preview
        );
}

module needletail_motor_references() {
  for (i = [0 : len(needletail_motor_mounting_face_positions) - 1])
    translate(needletail_motor_mounting_face_positions[i])
      import(needletail_motor_reference_stl, convexity=10);
}

module needletail_vehicle() {
  if (show_axes) needletail_axes();
  needletail_outer_mold_line();
  if (show_motors)
    color("#25282c")
      if (needletail_motor_mode == "accurate")
        needletail_motor_references();
      else
        needletail_motor_envelopes();
  if (show_propeller_discs)
    for (i = [0 : len(needletail_propeller_positions) - 1])
      needletail_propeller_disc(needletail_propeller_positions[i], needletail_propeller_diameter);
  if (show_generated_propellers)
    for (i = [0 : len(needletail_propeller_positions) - 1])
      needletail_generated_propeller(needletail_propeller_positions[i], needletail_propeller_directions[i]);
}

needletail_vehicle();
"""
        path.write_text(text, encoding="utf-8")

    def export_meshes(self, outer: MeshData, cfd_clean: MeshData, with_motors: MeshData, with_propellers: MeshData) -> None:
        mesh_dir = self.output_dir / "mesh"
        exports = [
            (mesh_dir / "needletail_outer_mold_line.stl", outer),
            (mesh_dir / "needletail_with_motors.stl", with_motors),
            (mesh_dir / "needletail_with_propellers.stl", with_propellers),
            (mesh_dir / "needletail_cfd_clean.stl", cfd_clean),
        ]
        for path, mesh in exports:
            self.component_stats[path.name] = write_stl(path, mesh)
            self.generated_files.append(str(path))

    def export_openfoam(self, cfd_wall: MeshData) -> None:
        cfg = self.cfg.get("openfoam", {})
        if not cfg.get("enabled", False):
            self.openfoam_exports = {"enabled": False}
            return

        tri_surface_dir = self.resolve_path(cfg.get("tri_surface_dir", "generated/openfoam/constant/triSurface"))
        ensure_dir(tri_surface_dir)
        wall_name = str(cfg.get("wall_surface_name", "needletail_wall"))
        wall_stl = tri_surface_dir / f"{wall_name}.stl"
        wall_stl_m = tri_surface_dir / f"{wall_name}_m.stl"
        wall_stats = write_stl(wall_stl, cfd_wall)
        cfd_wall_m = MeshData(
            name=f"{cfd_wall.name}_meters",
            vertices=[(x * 0.001, y * 0.001, z * 0.001) for x, y, z in cfd_wall.vertices],
            faces=list(cfd_wall.faces),
            metadata=dict(cfd_wall.metadata),
        )
        wall_stats_m = write_ascii_stl(wall_stl_m, cfd_wall, scale=0.001, solid_name=wall_name)
        self.generated_files.append(str(wall_stl))
        self.generated_files.append(str(wall_stl_m))

        system_dir = tri_surface_dir.parents[1] / "system"
        constant_dir = tri_surface_dir.parent
        zero_dir = tri_surface_dir.parents[1] / "0"
        ensure_dir(system_dir)
        ensure_dir(constant_dir)
        ensure_dir(zero_dir)
        feature_dict = system_dir / "surfaceFeaturesDict"
        feature_dict.write_text(
            self.openfoam_header("dictionary", "surfaceFeaturesDict")
            + f"""surfaces
(
    "{wall_stl_m.name}"
);

includedAngle       150;
geometricTestOnly   yes;

subsetFeatures
{{
    nonManifoldEdges    yes;
    openEdges           yes;
}}

trimFeatures
{{
    minElem             0;
    minLen              0.0;
}}

writeObj            yes;
verboseObj          no;
""",
            encoding="utf-8",
        )
        self.generated_files.append(str(feature_dict))

        case_dir = tri_surface_dir.parents[1]
        case_files = self.write_openfoam_case_files(cfg, cfd_wall_m, wall_stl_m, case_dir, zero_dir, constant_dir, system_dir, wall_name)
        self.generated_files.extend(str(path) for path in case_files)

        self.openfoam_exports = {
            "enabled": True,
            "wall_surface": str(wall_stl.relative_to(self.project_root)),
            "wall_surface_meters": str(wall_stl_m.relative_to(self.project_root)),
            "surfaceFeaturesDict": str(feature_dict.relative_to(self.project_root)),
            "case_dir": str(tri_surface_dir.parents[1].relative_to(self.project_root)),
            "include_motors_in_wall": bool(cfg.get("include_motors_in_wall", True)),
            "include_propellers_in_wall": bool(cfg.get("include_propellers_in_wall", False)),
            "wall_stats": wall_stats,
            "wall_stats_meters": wall_stats_m,
            "freestream_velocity_mps": [-float(cfg.get("freestream_speed_mps", 20.0)), 0.0, 0.0],
            "solver": str(cfg.get("solver", "simpleFoam")),
            "note": cfg.get("note"),
        }

    def write_openfoam_case_files(
        self,
        cfg: dict,
        cfd_wall_m: MeshData,
        wall_stl_m: Path,
        case_dir: Path,
        zero_dir: Path,
        constant_dir: Path,
        system_dir: Path,
        wall_name: str,
    ) -> list[Path]:
        speed = float(cfg.get("freestream_speed_mps", 20.0))
        nu = float(cfg.get("air_kinematic_viscosity_m2_s", 1.5e-5))
        turbulence_intensity = float(cfg.get("turbulence_intensity", 0.05))
        turbulent_viscosity_ratio = float(cfg.get("turbulent_viscosity_ratio", 10.0))
        reference_area = float(cfg.get("reference_area_m2", 0.015))
        base_cell = float(cfg.get("base_cell_size_m", 0.04))
        end_time = int(cfg.get("end_time", 500))
        write_interval = int(cfg.get("write_interval", 100))
        solver = str(cfg.get("solver", "simpleFoam"))
        bounds = cfd_wall_m.bounds()
        min_x, min_y, min_z = bounds["min"]
        max_x, max_y, max_z = bounds["max"]
        length = max(max_x - min_x, 1e-6)
        span_y = max_y - min_y
        span_z = max_z - min_z
        side_pad = max(float(cfg.get("side_lengths", 5.0)) * length, span_y, span_z)
        domain_min_x = min_x - float(cfg.get("downstream_lengths", 8.0)) * length
        domain_max_x = max_x + float(cfg.get("upstream_lengths", 4.0)) * length
        domain_min_y = min_y - side_pad
        domain_max_y = max_y + side_pad
        domain_min_z = min_z - side_pad
        domain_max_z = max_z + side_pad
        nx = max(10, int(np.ceil((domain_max_x - domain_min_x) / base_cell)))
        ny = max(10, int(np.ceil((domain_max_y - domain_min_y) / base_cell)))
        nz = max(10, int(np.ceil((domain_max_z - domain_min_z) / base_cell)))
        location_in_mesh = [
            domain_max_x - 0.12 * (domain_max_x - domain_min_x),
            domain_max_y - 0.20 * (domain_max_y - domain_min_y),
            0.5 * (domain_min_z + domain_max_z),
        ]

        k = 1.5 * (speed * turbulence_intensity) ** 2
        turbulent_length_scale = max(0.07 * length, 1e-5)
        omega = (k**0.5) / (0.09**0.25 * turbulent_length_scale)
        nut = turbulent_viscosity_ratio * nu
        re_length = speed * length / nu if nu > 0 else 0.0

        files: list[Path] = []
        files.append(self.write_openfoam_field_u(zero_dir / "U", speed, wall_name))
        files.append(self.write_openfoam_field_p(zero_dir / "p", wall_name))
        files.append(self.write_openfoam_field_k(zero_dir / "k", k, wall_name))
        files.append(self.write_openfoam_field_omega(zero_dir / "omega", omega, wall_name))
        files.append(self.write_openfoam_field_nut(zero_dir / "nut", nut, wall_name))
        files.append(self.write_openfoam_transport(constant_dir / "transportProperties", nu))
        files.append(self.write_openfoam_turbulence(constant_dir / "turbulenceProperties"))
        files.append(
            self.write_openfoam_block_mesh(
                system_dir / "blockMeshDict",
                [domain_min_x, domain_min_y, domain_min_z],
                [domain_max_x, domain_max_y, domain_max_z],
                [nx, ny, nz],
            )
        )
        files.append(
            self.write_openfoam_snappy(
                system_dir / "snappyHexMeshDict",
                wall_stl_m.name,
                wall_name,
                location_in_mesh,
                int(cfg.get("surface_refinement_min", 3)),
                int(cfg.get("surface_refinement_max", 4)),
                int(cfg.get("feature_refinement_level", 3)),
                int(cfg.get("cells_between_levels", 3)),
            )
        )
        files.append(self.write_openfoam_control(system_dir / "controlDict", solver, end_time, write_interval, speed, length, reference_area, wall_name))
        files.append(self.write_openfoam_fv_schemes(system_dir / "fvSchemes"))
        files.append(self.write_openfoam_fv_solution(system_dir / "fvSolution"))
        files.append(self.write_openfoam_readme(case_dir / "README.md", speed, length, re_length, reference_area, wall_stl_m.name))
        files.append(self.write_openfoam_allrun(case_dir / "Allrun", solver))
        return files

    @staticmethod
    def openfoam_header(class_name: str, object_name: str) -> str:
        return f"""/*--------------------------------*- C++ -*----------------------------------*\\
| NeedleTail generated OpenFOAM case                                        |
\\*---------------------------------------------------------------------------*/
FoamFile
{{
    version     2.0;
    format      ascii;
    class       {class_name};
    object      {object_name};
}}
// * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * //

"""

    def write_openfoam_field_u(self, path: Path, speed: float, wall_name: str) -> Path:
        u = clean_float(-speed)
        path.write_text(
            self.openfoam_header("volVectorField", "U")
            + f"""dimensions      [0 1 -1 0 0 0 0];

internalField   uniform ({u} 0 0);

boundaryField
{{
    inlet
    {{
        type            fixedValue;
        value           uniform ({u} 0 0);
    }}
    outlet
    {{
        type            zeroGradient;
    }}
    farfield
    {{
        type            slip;
    }}
    {wall_name}
    {{
        type            noSlip;
    }}
}}
""",
            encoding="utf-8",
        )
        return path

    def write_openfoam_field_p(self, path: Path, wall_name: str) -> Path:
        path.write_text(
            self.openfoam_header("volScalarField", "p")
            + f"""dimensions      [0 2 -2 0 0 0 0];

internalField   uniform 0;

boundaryField
{{
    inlet
    {{
        type            zeroGradient;
    }}
    outlet
    {{
        type            fixedValue;
        value           uniform 0;
    }}
    farfield
    {{
        type            zeroGradient;
    }}
    {wall_name}
    {{
        type            zeroGradient;
    }}
}}
""",
            encoding="utf-8",
        )
        return path

    def write_openfoam_field_k(self, path: Path, value: float, wall_name: str) -> Path:
        k = clean_float(value)
        path.write_text(
            self.openfoam_header("volScalarField", "k")
            + f"""dimensions      [0 2 -2 0 0 0 0];

internalField   uniform {k};

boundaryField
{{
    inlet
    {{
        type            fixedValue;
        value           uniform {k};
    }}
    outlet
    {{
        type            zeroGradient;
    }}
    farfield
    {{
        type            zeroGradient;
    }}
    {wall_name}
    {{
        type            kqRWallFunction;
        value           uniform {k};
    }}
}}
""",
            encoding="utf-8",
        )
        return path

    def write_openfoam_field_omega(self, path: Path, value: float, wall_name: str) -> Path:
        omega = clean_float(value)
        path.write_text(
            self.openfoam_header("volScalarField", "omega")
            + f"""dimensions      [0 0 -1 0 0 0 0];

internalField   uniform {omega};

boundaryField
{{
    inlet
    {{
        type            fixedValue;
        value           uniform {omega};
    }}
    outlet
    {{
        type            zeroGradient;
    }}
    farfield
    {{
        type            zeroGradient;
    }}
    {wall_name}
    {{
        type            omegaWallFunction;
        value           uniform {omega};
    }}
}}
""",
            encoding="utf-8",
        )
        return path

    def write_openfoam_field_nut(self, path: Path, value: float, wall_name: str) -> Path:
        nut = clean_float(value)
        path.write_text(
            self.openfoam_header("volScalarField", "nut")
            + f"""dimensions      [0 2 -1 0 0 0 0];

internalField   uniform {nut};

boundaryField
{{
    inlet
    {{
        type            calculated;
        value           uniform {nut};
    }}
    outlet
    {{
        type            calculated;
        value           uniform {nut};
    }}
    farfield
    {{
        type            calculated;
        value           uniform {nut};
    }}
    {wall_name}
    {{
        type            nutkWallFunction;
        value           uniform 0;
    }}
}}
""",
            encoding="utf-8",
        )
        return path

    def write_openfoam_transport(self, path: Path, nu: float) -> Path:
        path.write_text(
            self.openfoam_header("dictionary", "transportProperties")
            + f"""transportModel  Newtonian;

nu              [0 2 -1 0 0 0 0] {clean_float(nu)};
""",
            encoding="utf-8",
        )
        return path

    def write_openfoam_turbulence(self, path: Path) -> Path:
        path.write_text(
            self.openfoam_header("dictionary", "turbulenceProperties")
            + """simulationType  RAS;

RAS
{
    RASModel        kOmegaSST;
    turbulence      on;
    printCoeffs     on;
}
""",
            encoding="utf-8",
        )
        return path

    def write_openfoam_block_mesh(self, path: Path, min_v: list[float], max_v: list[float], cells: list[int]) -> Path:
        xmin, ymin, zmin = [clean_float(v) for v in min_v]
        xmax, ymax, zmax = [clean_float(v) for v in max_v]
        nx, ny, nz = cells
        path.write_text(
            self.openfoam_header("dictionary", "blockMeshDict")
            + f"""convertToMeters 1;

vertices
(
    ({xmin} {ymin} {zmin})
    ({xmax} {ymin} {zmin})
    ({xmax} {ymax} {zmin})
    ({xmin} {ymax} {zmin})
    ({xmin} {ymin} {zmax})
    ({xmax} {ymin} {zmax})
    ({xmax} {ymax} {zmax})
    ({xmin} {ymax} {zmax})
);

blocks
(
    hex (0 1 2 3 4 5 6 7) ({nx} {ny} {nz}) simpleGrading (1 1 1)
);

edges
(
);

boundary
(
    inlet
    {{
        type patch;
        faces ((1 5 6 2));
    }}
    outlet
    {{
        type patch;
        faces ((0 3 7 4));
    }}
    farfield
    {{
        type patch;
        faces
        (
            (0 4 5 1)
            (3 2 6 7)
            (0 1 2 3)
            (4 7 6 5)
        );
    }}
);

mergePatchPairs
(
);
""",
            encoding="utf-8",
        )
        return path

    def write_openfoam_snappy(
        self,
        path: Path,
        stl_name: str,
        wall_name: str,
        location_in_mesh: list[float],
        ref_min: int,
        ref_max: int,
        feature_level: int,
        cells_between_levels: int,
    ) -> Path:
        loc = " ".join(clean_float(v) for v in location_in_mesh)
        path.write_text(
            self.openfoam_header("dictionary", "snappyHexMeshDict")
            + f"""castellatedMesh true;
snap            true;
addLayers       false;

geometry
{{
    {wall_name}
    {{
        type triSurface;
        file "{stl_name}";
    }}
}}

castellatedMeshControls
{{
    maxLocalCells       1000000;
    maxGlobalCells      4000000;
    minRefinementCells  0;
    maxLoadUnbalance    0.10;
    nCellsBetweenLevels {cells_between_levels};

    features
    (
        {{
            file "{Path(stl_name).with_suffix('.eMesh').name}";
            level {feature_level};
        }}
    );

    refinementSurfaces
    {{
        {wall_name}
        {{
            level ({ref_min} {ref_max});
            patchInfo
            {{
                type wall;
            }}
        }}
    }}

    resolveFeatureAngle 30;
    refinementRegions
    {{
    }}
    locationInMesh ({loc});
    allowFreeStandingZoneFaces true;
}}

snapControls
{{
    nSmoothPatch        3;
    tolerance           2.0;
    nSolveIter          30;
    nRelaxIter          5;
    nFeatureSnapIter    10;
    implicitFeatureSnap false;
    explicitFeatureSnap true;
    multiRegionFeatureSnap false;
}}

addLayersControls
{{
    relativeSizes       true;
    layers              {{}}
    expansionRatio      1.2;
    finalLayerThickness 0.3;
    minThickness        0.1;
    nGrow               0;
    featureAngle        60;
    nRelaxIter          5;
    nSmoothSurfaceNormals 1;
    nSmoothNormals      3;
    nSmoothThickness    10;
    maxFaceThicknessRatio 0.5;
    maxThicknessToMedialRatio 0.3;
    minMedianAxisAngle  90;
    nBufferCellsNoExtrude 0;
    nLayerIter          50;
}}

meshQualityControls
{{
    maxNonOrtho         65;
    maxBoundarySkewness 20;
    maxInternalSkewness 4;
    maxConcave          80;
    minFlatness         0.5;
    minVol              1e-13;
    minTetQuality       1e-30;
    minArea             -1;
    minTwist            0.02;
    minDeterminant      0.001;
    minFaceWeight       0.02;
    minVolRatio         0.01;
    minTriangleTwist    -1;
    nSmoothScale        4;
    errorReduction      0.75;
}}

debug           0;
mergeTolerance 1e-6;
""",
            encoding="utf-8",
        )
        return path

    def write_openfoam_control(
        self,
        path: Path,
        solver: str,
        end_time: int,
        write_interval: int,
        speed: float,
        length: float,
        reference_area: float,
        wall_name: str,
    ) -> Path:
        path.write_text(
            self.openfoam_header("dictionary", "controlDict")
            + f"""application     {solver};

startFrom       startTime;
startTime       0;
stopAt          endTime;
endTime         {end_time};
deltaT          1;
writeControl    timeStep;
writeInterval   {write_interval};
purgeWrite      0;
writeFormat     ascii;
writePrecision  6;
writeCompression off;
timeFormat      general;
timePrecision   6;
runTimeModifiable true;

functions
{{
    forceCoeffs
    {{
        type            forceCoeffs;
        libs            ("libforces.so");
        patches         ({wall_name});
        rho             rhoInf;
        rhoInf          1.225;
        CofR            (0 0 0);
        liftDir         (0 0 1);
        dragDir         (-1 0 0);
        pitchAxis       (0 1 0);
        magUInf         {clean_float(speed)};
        lRef            {clean_float(length)};
        Aref            {clean_float(reference_area)};
        writeControl    timeStep;
        writeInterval   1;
    }}
}}
""",
            encoding="utf-8",
        )
        return path

    def write_openfoam_fv_schemes(self, path: Path) -> Path:
        path.write_text(
            self.openfoam_header("dictionary", "fvSchemes")
            + """ddtSchemes
{
    default         steadyState;
}

gradSchemes
{
    default         Gauss linear;
    grad(U)         cellLimited Gauss linear 1;
}

divSchemes
{
    default         none;
    div(phi,U)      bounded Gauss linearUpwindV grad(U);
    div(phi,k)      bounded Gauss upwind;
    div(phi,omega)  bounded Gauss upwind;
    div((nuEff*dev2(T(grad(U))))) Gauss linear;
}

laplacianSchemes
{
    default         Gauss linear corrected;
}

interpolationSchemes
{
    default         linear;
}

snGradSchemes
{
    default         corrected;
}

wallDist
{
    method          meshWave;
}
""",
            encoding="utf-8",
        )
        return path

    def write_openfoam_fv_solution(self, path: Path) -> Path:
        path.write_text(
            self.openfoam_header("dictionary", "fvSolution")
            + """solvers
{
    p
    {
        solver          GAMG;
        tolerance       1e-7;
        relTol          0.01;
        smoother        GaussSeidel;
    }

    "(U|k|omega)"
    {
        solver          smoothSolver;
        smoother        symGaussSeidel;
        tolerance       1e-8;
        relTol          0.1;
    }
}

SIMPLE
{
    nNonOrthogonalCorrectors 0;
    consistent      yes;

    residualControl
    {
        p           1e-4;
        U           1e-5;
        k           1e-5;
        omega       1e-5;
    }
}

relaxationFactors
{
    fields
    {
        p           0.3;
    }
    equations
    {
        U           0.7;
        k           0.7;
        omega       0.7;
    }
}
""",
            encoding="utf-8",
        )
        return path

    def write_openfoam_readme(self, path: Path, speed: float, length: float, re_length: float, reference_area: float, stl_name: str) -> Path:
        path.write_text(
            "# NeedleTail OpenFOAM case\n\n"
            "Steady incompressible external-flow setup for `simpleFoam`.\n\n"
            f"- Aircraft body axes: +X is forward.\n"
            f"- Aircraft motion: +X at {clean_float(speed)} m/s.\n"
            f"- Stationary-body freestream used by the case: ({clean_float(-speed)} 0 0) m/s.\n"
            f"- Characteristic length: {clean_float(length)} m.\n"
            f"- Reynolds number by length: {clean_float(re_length)}.\n"
            f"- Reference area for forceCoeffs: {clean_float(reference_area)} m^2.\n"
            f"- CFD wall STL: `constant/triSurface/{stl_name}`.\n"
            "- Propeller visuals are excluded from this wall surface; use actuator disk, MRF, or AMI separately.\n\n"
            "Run from this directory in an OpenFOAM shell:\n\n"
            "```bash\n"
            "surfaceFeatures\n"
            "blockMesh\n"
            "snappyHexMesh -overwrite\n"
            "checkMesh\n"
            "simpleFoam\n"
            "foamToVTK -latestTime -nearCellValue -fields '(p U)' -useTimeName\n"
            "```\n",
            encoding="utf-8",
        )
        return path

    def write_openfoam_allrun(self, path: Path, solver: str) -> Path:
        path.write_text(
            "#!/bin/sh\n"
            "set -e\n"
            "surfaceFeatures\n"
            "blockMesh\n"
            "snappyHexMesh -overwrite\n"
            "checkMesh\n"
            f"{solver}\n"
            "foamToVTK -latestTime -nearCellValue -fields '(p U)' -useTimeName\n",
            encoding="utf-8",
        )
        return path

    def export_previews(self, mesh: MeshData) -> None:
        for view in ["top", "side", "front", "perspective"]:
            path = self.output_dir / "preview" / f"{view}.png"
            write_preview_png(path, mesh, view)
            self.generated_files.append(str(path))

    def export_metadata(self, outer: MeshData, cfd_clean: MeshData, with_motors: MeshData, with_propellers: MeshData) -> None:
        metadata_dir = self.output_dir / "metadata"
        metadata_files = [
            metadata_dir / "manifest.json",
            metadata_dir / "geometry_report.json",
            metadata_dir / "validation_report.json",
        ]
        self.generated_files.extend(str(path) for path in metadata_files)
        source_step = self.resolve_path(self.cfg["assets"]["motor_step_source"])
        motor_reference = self.resolve_path(self.cfg["assets"]["motor_reference_stl"])
        for artifact in [
            motor_reference,
            motor_reference.with_name("motor_reference_metadata.json"),
            motor_reference.with_name("motor_reference_side.png"),
            motor_reference.with_name("motor_reference_top.png"),
        ]:
            if artifact.exists():
                self.generated_files.append(str(artifact))
        if source_step.exists():
            motor_note = self.output_dir / "motor" / "README.md"
            motor_note.write_text(
                "# Motor reference\n\n"
                f"Authoritative source: `{source_step}`\n\n"
                "OpenSCAD cannot import STEP directly. Run `python scripts/convert_motor_step.py` after installing "
                "CadQuery or FreeCAD to generate `generated/motor/motor_reference.stl`. Until then, the generator "
                "uses the configured smooth motor envelope.\n",
                encoding="utf-8",
            )
            self.generated_files.append(str(motor_note))

        motor_cfg = self.cfg["motor"]
        motor_front_offset = max(float(motor_cfg["bell_length_mm"]), self.step_motor_reference_length_mm())
        motor_front_x = float(motor_cfg["mounting_face_x_mm"]) + motor_front_offset
        propeller_is_puller = all(item["position_mm"][0] > motor_front_x for item in self.propeller_positions)

        manifest = {
            "project": self.cfg["project"],
            "quality": self.quality_name,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "config": str(self.config_path),
            "files": sorted(str(Path(file).relative_to(self.project_root)) for file in self.generated_files),
        }
        geometry_report = {
            "units": "mm",
            "coordinate_system": self.cfg["project"]["coordinate_system"],
            "airfoil": self.cfg["airfoil"],
            "loop_method": "ordered resampled closed loops with matching vertex counts per loft",
            "section_loop_points": self.loop_count,
            "motor_positions": self.motor_positions,
            "motor_geometry": {
                "bell_diameter_mm": float(motor_cfg["bell_diameter_mm"]),
                "bell_length_mm": float(motor_cfg["bell_length_mm"]),
                "overall_length_mm": float(motor_cfg["overall_length_mm"]),
                "visual_length_mm": motor_front_offset,
            },
            "propeller_positions": self.propeller_positions,
            "propeller_configuration": {
                "requested": self.cfg["propeller"].get("configuration", "puller"),
                "validated_as_puller": propeller_is_puller,
                "flight_direction": "+X",
                "motor_front_reference_x_mm": motor_front_x,
                "motor_front_offset_mm": motor_front_offset,
                "rule": "puller requires propeller plane x to be greater than the motor front reference x",
            },
            "bounds": {
                "outer_mold_line": outer.bounds(),
                "cfd_clean": cfd_clean.bounds(),
                "with_motors": with_motors.bounds(),
                "with_propellers": with_propellers.bounds(),
            },
            "openfoam": self.openfoam_exports,
            "motor_step_source": self.cfg["motor"]["authoritative_step"],
            "propeller_note": self.cfg["propeller"]["note"],
        }
        validation_report = {
            "mesh_exports": self.component_stats,
            "checks": {
                "matching_loop_counts": True,
                "ordered_3d_station_loops": True,
                "explicit_triangular_faces": True,
                "end_caps": True,
                "propeller_puller_configuration": propeller_is_puller,
                "step_motor_conversion_performed": self.resolve_path(self.cfg["assets"]["motor_reference_stl"]).exists(),
                "mesh_boolean_union_performed": self.boolean_union_performed,
                "openfoam_wall_surface_exported": bool(self.openfoam_exports.get("enabled")),
                "openfoam_wall_includes_motors": bool(self.openfoam_exports.get("include_motors_in_wall")),
                "openfoam_wall_excludes_propellers": not bool(self.openfoam_exports.get("include_propellers_in_wall")),
                "cad_kernel_boolean_union_performed": False,
            },
            "limitations": self.validation_limitations(),
        }
        write_json(metadata_files[0], manifest)
        write_json(metadata_files[1], geometry_report)
        write_json(metadata_files[2], validation_report)

    def step_motor_reference_length_mm(self) -> float:
        metadata_path = self.resolve_path(self.cfg["assets"]["motor_reference_stl"]).with_name("motor_reference_metadata.json")
        if not metadata_path.exists():
            return 0.0
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return 0.0
        bbox = metadata.get("aligned_output_bounding_box_mm") or {}
        try:
            return float(bbox.get("xlen", 0.0))
        except (TypeError, ValueError):
            return 0.0

    def validation_limitations(self) -> list[str]:
        limitations = [
            "Generated propellers are optional visualization geometry and are not faithful Nazgul T4030 blade scans.",
        ]
        if self.boolean_union_performed:
            limitations.append(
                "needletail_cfd_clean.stl is a Manifold3D mesh boolean union, not a native STEP/OpenCascade CAD solid."
            )
        else:
            limitations.append(
                "needletail_cfd_clean.stl fell back to the deterministic component-shell assembly because mesh boolean union was unavailable or failed."
            )
            if self.boolean_union_error:
                limitations.append(self.boolean_union_error)
        if not self.resolve_path(self.cfg["assets"]["motor_reference_stl"]).exists():
            limitations.append(
                "The XING2 STEP file remains the authoritative motor source; this run uses a smooth envelope because the STEP-derived STL has not been generated."
            )
        else:
            limitations.append(
                "The STEP-derived motor STL is aligned for OpenSCAD reference use but remains detailed and non-watertight; use motor_mode=\"envelope\" for CFD unless the accurate mesh is further cleaned."
            )
        return limitations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate the NeedleTail aerodynamic model.")
    parser.add_argument("--config", default="config/needletail.yaml", help="Path to the YAML design configuration.")
    parser.add_argument("--quality", choices=["preview", "cfd"], help="Override the configured quality level.")
    args = parser.parse_args(argv)

    generator = NeedleTailGenerator(Path(args.config), quality_override=args.quality)
    generator.run()
    print(f"Generated NeedleTail geometry in {generator.output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
