from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class DesignVariable:
    name: str
    kind: str
    low: float
    high: float
    baseline: float
    transform: str
    path: str | None = None
    unit: str | None = None

    def denormalize(self, value: float) -> float:
        clamped = min(1.0, max(0.0, float(value)))
        raw = self.low + (self.high - self.low) * clamped
        if self.kind == "int":
            return float(round(raw))
        return float(raw)


class SearchSpace:
    def __init__(self, variables: list[DesignVariable]) -> None:
        self.variables = variables

    @classmethod
    def from_yaml(cls, path: Path) -> "SearchSpace":
        payload = yaml.safe_load(path.read_text(encoding="utf-8"))
        variables = [
            DesignVariable(
                name=str(item["name"]),
                kind=str(item.get("kind", "float")),
                low=float(item["low"]),
                high=float(item["high"]),
                baseline=float(item.get("baseline", item["low"])),
                transform=str(item["transform"]),
                path=item.get("path"),
                unit=item.get("unit"),
            )
            for item in payload.get("variables", [])
        ]
        if not variables:
            raise ValueError(f"No optimization variables found in {path}")
        return cls(variables)

    def suggest_normalized(self, trial: Any) -> dict[str, float]:
        return {variable.name: float(trial.suggest_float(variable.name, 0.0, 1.0)) for variable in self.variables}

    def denormalize(self, normalized: dict[str, float]) -> dict[str, float]:
        result: dict[str, float] = {}
        for variable in self.variables:
            result[variable.name] = variable.denormalize(normalized[variable.name])
        return result

    def baseline_normalized(self) -> dict[str, float]:
        result: dict[str, float] = {}
        for variable in self.variables:
            span = variable.high - variable.low
            result[variable.name] = 0.5 if span == 0 else (variable.baseline - variable.low) / span
        return result

    def apply(self, base_cfg: dict[str, Any], parameters: dict[str, float]) -> dict[str, Any]:
        cfg = deepcopy(base_cfg)
        for variable in self.variables:
            value = parameters[variable.name]
            if variable.transform == "set_path":
                if not variable.path:
                    raise ValueError(f"{variable.name} uses set_path without a path")
                set_path(cfg, variable.path, round_for_yaml(value))
            elif variable.transform == "scale_fuselage_width":
                scale_fuselage_dimension(cfg, "width_mm", "max_width_mm", value)
            elif variable.transform == "scale_fuselage_height":
                scale_fuselage_dimension(cfg, "height_mm", "max_height_mm", value)
            else:
                raise ValueError(f"Unsupported transform for {variable.name}: {variable.transform}")

        if float(cfg.get("motor", {}).get("front_fairing_length_mm", 0.0)) > 0:
            cfg.setdefault("motor", {})["front_fairing_enabled"] = True
        return cfg


def round_for_yaml(value: float) -> float:
    return round(float(value), 6)


def set_path(cfg: dict[str, Any], dotted_path: str, value: Any) -> None:
    current: Any = cfg
    parts = dotted_path.split(".")
    for part in parts[:-1]:
        current = current[part]
    current[parts[-1]] = value


def scale_fuselage_dimension(cfg: dict[str, Any], station_key: str, max_key: str, scale: float) -> None:
    fuselage = cfg["fuselage"]
    fuselage[max_key] = round_for_yaml(float(fuselage[max_key]) * scale)
    for station in fuselage.get("explicit_stations", []):
        station[station_key] = round_for_yaml(float(station[station_key]) * scale)

    if station_key == "width_mm":
        return

    tip_scale = scale
    for key in ["nose_tip_diameter_mm", "tail_cutoff_diameter_mm"]:
        if key in fuselage:
            fuselage[key] = round_for_yaml(float(fuselage[key]) * tip_scale)
