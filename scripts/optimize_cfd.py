from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from needletail.optimization.candidate import candidate_hash
from needletail.optimization.cfd_runner import assert_under, evaluate_candidate
from needletail.optimization.constraints import ConstraintSet
from needletail.optimization.search_space import SearchSpace
from needletail.optimization.storage import collect_results, stagnated, write_manifest, write_summary


def load_yaml(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def constraint_values_from_trial(frozen_trial: Any) -> list[float]:
    values = frozen_trial.user_attrs.get("constraint_values", [])
    return [float(value) for value in values]


def load_optuna():
    try:
        import optuna
    except ImportError as exc:
        raise SystemExit(
            "Optuna is required for the optimizer. Install it with:\n"
            "  python -m pip install -r requirements-optimization.txt"
        ) from exc
    return optuna


def make_sampler(optuna: Any, sampler_name: str, seed: int | None, startup_trials: int):
    if sampler_name == "random":
        return optuna.samplers.RandomSampler(seed=seed)

    if sampler_name == "tpe":
        return optuna.samplers.TPESampler(
            seed=seed,
            n_startup_trials=startup_trials,
            constraints_func=constraint_values_from_trial,
            multivariate=True,
            group=True,
        )

    if sampler_name in {"gp", "auto"}:
        try:
            import scipy  # noqa: F401
            import torch  # noqa: F401

            return optuna.samplers.GPSampler(
                seed=seed,
                n_startup_trials=startup_trials,
                deterministic_objective=False,
                constraints_func=constraint_values_from_trial,
            )
        except Exception as exc:  # noqa: BLE001
            if sampler_name == "gp":
                raise SystemExit(
                    "Optuna GPSampler requires Optuna plus scipy and torch. Install with:\n"
                    "  python -m pip install -r requirements-optimization.txt"
                ) from exc
            return optuna.samplers.TPESampler(
                seed=seed,
                n_startup_trials=startup_trials,
                constraints_func=constraint_values_from_trial,
                multivariate=True,
                group=True,
            )

    raise ValueError(f"Unsupported sampler: {sampler_name}")


def enqueue_baseline(study: Any, search_space: SearchSpace) -> None:
    try:
        study.enqueue_trial(search_space.baseline_normalized(), skip_if_exists=True)
    except TypeError:
        study.enqueue_trial(search_space.baseline_normalized())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run a resumable NeedleTail CFD optimization study.")
    parser.add_argument("--config", default="config/needletail.yaml", help="Baseline NeedleTail YAML config.")
    parser.add_argument("--search-space", default="config/optimization/search_space.yaml", help="Normalized design-variable bounds.")
    parser.add_argument("--constraints", default="config/optimization/constraints.yaml", help="Hard feasibility constraints.")
    parser.add_argument("--operating-points", default="config/optimization/operating_points.yaml", help="Operating point definitions.")
    parser.add_argument("--mesh", default="config/optimization/mesh_high.yaml", help="Mesh tier for optimizer evaluations.")
    parser.add_argument("--output-root", default="generated/optimization/study_001", help="Study directory.")
    parser.add_argument("--study-name", default="needletail_cfd_optimizer", help="Optuna study name.")
    parser.add_argument("--trials", type=int, default=30, help="Number of new trials to evaluate this run.")
    parser.add_argument("--timeout-s", type=int, default=7200, help="OpenFOAM timeout per candidate.")
    parser.add_argument("--sampler", choices=["auto", "gp", "tpe", "random"], default="auto", help="Optimizer sampler.")
    parser.add_argument("--startup-trials", type=int, default=10, help="Initial random/quasi-random trials before model-guided sampling.")
    parser.add_argument("--seed", type=int, default=7, help="Sampler random seed.")
    parser.add_argument("--skip-openfoam", action="store_true", help="Generate and constrain geometry only; use a geometry proxy objective.")
    parser.add_argument("--no-baseline", action="store_true", help="Do not enqueue the current baseline as the first trial.")
    parser.add_argument("--min-feasible", type=int, default=30, help="Minimum feasible CFD trials before stagnation stopping can trigger.")
    parser.add_argument("--stagnation-window", type=int, default=15, help="Feasible-trial window for stagnation stopping.")
    parser.add_argument("--min-improvement", type=float, default=0.005, help="Minimum meaningful fractional improvement over the stagnation window.")
    args = parser.parse_args(argv)

    optuna = load_optuna()
    base_config_path = PROJECT_ROOT / args.config
    search_space_path = PROJECT_ROOT / args.search_space
    constraints_path = PROJECT_ROOT / args.constraints
    operating_points_path = PROJECT_ROOT / args.operating_points
    mesh_path = PROJECT_ROOT / args.mesh
    output_root = PROJECT_ROOT / args.output_root
    assert_under(output_root, PROJECT_ROOT)
    output_root.mkdir(parents=True, exist_ok=True)

    baseline_config_text = base_config_path.read_text(encoding="utf-8")
    base_cfg = yaml.safe_load(baseline_config_text)
    search_space = SearchSpace.from_yaml(search_space_path)
    constraints = ConstraintSet.from_yaml(constraints_path)
    operating_points = load_yaml(operating_points_path)
    operating_point = dict(operating_points["primary"])
    mesh_cfg = load_yaml(mesh_path)

    sampler = make_sampler(optuna, args.sampler, args.seed, args.startup_trials)
    storage_url = f"sqlite:///{(output_root / 'study.db').as_posix()}"
    study = optuna.create_study(
        study_name=args.study_name,
        storage=storage_url,
        load_if_exists=True,
        direction="minimize",
        sampler=sampler,
    )
    if not args.no_baseline and len(study.trials) == 0:
        enqueue_baseline(study, search_space)

    write_manifest(
        output_root,
        {
            "baseline_config": args.config,
            "search_space": args.search_space,
            "constraints": args.constraints,
            "operating_points": args.operating_points,
            "mesh": args.mesh,
            "sampler": args.sampler,
            "study_name": args.study_name,
            "storage": storage_url,
            "skip_openfoam": args.skip_openfoam,
        },
    )

    for _ in range(args.trials):
        trial = study.ask()
        normalized = search_space.suggest_normalized(trial)
        parameters = search_space.denormalize(normalized)
        digest = candidate_hash(
            baseline_config_text=baseline_config_text,
            parameters=parameters,
            mesh_settings=mesh_cfg,
            operating_point=operating_point,
            project_root=PROJECT_ROOT,
        )
        trial_dir = output_root / f"trial_{trial.number:04d}_{digest[:12]}"

        result = evaluate_candidate(
            project_root=PROJECT_ROOT,
            study_root=output_root,
            trial_dir=trial_dir,
            trial_number=trial.number,
            candidate_hash=digest,
            base_cfg=base_cfg,
            search_space=search_space,
            parameters=parameters,
            normalized_parameters=normalized,
            mesh_cfg=mesh_cfg,
            operating_point=operating_point,
            constraints=constraints,
            timeout_s=args.timeout_s,
            skip_openfoam=args.skip_openfoam,
        )

        trial.set_user_attr("candidate_hash", result.candidate_hash)
        trial.set_user_attr("status", result.status)
        trial.set_user_attr("constraint_values", result.constraint_values)
        trial.set_user_attr("violations", [item.get("name", "") for item in result.violations])
        study.tell(trial, result.value_for_study())

        results = collect_results(output_root)
        write_summary(output_root, results, include_geometry_only=args.skip_openfoam)
        print(
            "trial {trial}: {status}, objective={objective:.6g}, hash={digest}".format(
                trial=result.trial_number,
                status=result.status,
                objective=result.value_for_study(),
                digest=result.candidate_hash[:12],
            )
        )

        if not args.skip_openfoam and stagnated(results, args.min_feasible, args.stagnation_window, args.min_improvement):
            print("Stopping: feasible-trial improvement is below the configured stagnation threshold.")
            break

    results = collect_results(output_root)
    write_summary(output_root, results, include_geometry_only=args.skip_openfoam)
    print(f"Wrote optimization study under {args.output_root}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
