from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any


GEOMETRY_INVALID = "GEOMETRY_INVALID"
GEOMETRY_ONLY = "GEOMETRY_ONLY"
MESH_FAILED = "MESH_FAILED"
SOLVER_FAILED = "SOLVER_FAILED"
NOT_CONVERGED = "NOT_CONVERGED"
FEASIBLE = "FEASIBLE"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def stable_json(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def git_commit(project_root: Path) -> str | None:
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=project_root,
            check=True,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    value = completed.stdout.strip()
    return value or None


def candidate_hash(
    *,
    baseline_config_text: str,
    parameters: dict[str, float],
    mesh_settings: dict[str, Any],
    operating_point: dict[str, Any],
    project_root: Path,
) -> str:
    payload = {
        "baseline_config_sha256": hashlib.sha256(baseline_config_text.encode("utf-8")).hexdigest(),
        "parameters": parameters,
        "mesh_settings": mesh_settings,
        "operating_point": operating_point,
        "git_commit": git_commit(project_root),
    }
    return hashlib.sha256(stable_json(payload).encode("utf-8")).hexdigest()


@dataclass
class TrialResult:
    trial_number: int
    candidate_hash: str
    status: str
    objective_name: str
    objective: float | None
    penalty_objective: float
    parameters: dict[str, float]
    normalized_parameters: dict[str, float]
    constraint_values: list[float] = field(default_factory=list)
    violations: list[dict[str, Any]] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    paths: dict[str, str] = field(default_factory=dict)
    error: str | None = None
    started_at: str = field(default_factory=utc_now)
    finished_at: str = field(default_factory=utc_now)

    def value_for_study(self) -> float:
        if self.objective is not None and self.status in {FEASIBLE, GEOMETRY_ONLY, NOT_CONVERGED}:
            return float(self.objective)
        return float(self.penalty_objective)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "TrialResult":
        return cls(**payload)


def write_trial_result(path: Path, result: TrialResult) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
