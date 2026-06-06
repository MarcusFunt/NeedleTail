from __future__ import annotations

from typing import Any


def check_force_convergence(metrics: dict[str, Any], convergence_cfg: dict[str, Any]) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    rows = int(metrics.get("force_rows", 0))
    min_rows = int(convergence_cfg.get("minimum_force_rows", 1))
    checks.append(
        {
            "name": "force_rows",
            "value": rows,
            "limit": min_rows,
            "margin": min_rows - rows,
            "message": f"force_rows must be >= {min_rows}",
        }
    )

    for metric_key, limit_key in [
        ("cd_tail_std", "maximum_cd_tail_std"),
        ("cl_tail_std", "maximum_cl_tail_std"),
    ]:
        if limit_key not in convergence_cfg:
            continue
        value = float(metrics.get(metric_key, 0.0))
        limit = float(convergence_cfg[limit_key])
        checks.append(
            {
                "name": metric_key,
                "value": value,
                "limit": limit,
                "margin": value - limit,
                "message": f"{metric_key} must be <= {limit:g}",
            }
        )

    violations = [check for check in checks if float(check["margin"]) > 0.0]
    return {
        "converged": not violations,
        "checks": checks,
        "violations": violations,
        "constraint_values": [float(check["margin"]) for check in checks],
    }
