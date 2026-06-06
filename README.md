# NeedleTail

Parametric first-version generator for the NeedleTail plus-layout aerodynamic model.

The source of truth is `config/needletail.yaml`. The Python generator turns that configuration into ordered loft point loops, triangulated mesh faces, 2D sketch exports, OpenSCAD polyhedron arrays, metadata, and validation reports.

## Generate

```powershell
python scripts/generate.py --config config/needletail.yaml
```

The configured default is the higher-resolution `cfd` preset. Use the faster preview preset with:

```powershell
python scripts/generate.py --config config/needletail.yaml --quality preview
```

For a single-body mesh boolean CFD export, install the optional Manifold3D backend:

```powershell
python -m pip install -r requirements-boolean.txt
```

Outputs are written under `generated/`:

- `generated/profiles/`: SVG section sketches and aircraft outline projections.
- `generated/cad/section_sketches.dxf`: DXF sketch interchange.
- `generated/scad/assembly_generated.scad`: OpenSCAD assembly.
- `generated/mesh/*.stl`: STL exports for the outer mold line, motor-envelope model, and propeller blade visualization.
- `generated/metadata/*.json`: manifest, geometry report, and validation report.
- `generated/preview/*.png`: quick visual checks.

Open `scad/NeedleTail.scad` in OpenSCAD after generation. It includes the generated assembly and exposes display switches for axes, motors, propeller discs, and optional generated propellers.

## Geometry Method

- Coordinate system: X forward, Y aircraft right, Z up.
- Propeller layout: puller. Propeller planes are forward of the motor bells along +X, not behind them in a pusher configuration.
- Four arms are generated from one arm function, with independent horizontal and vertical wing configuration blocks.
- Wings use NACA four-digit section loops with matching vertex counts between stations.
- Fuselage, pods, wing-pod blends, motors, and propeller discs are lofted from ordered loops with explicit triangular faces and end caps.
- SVG and DXF sketches come from the same loops used by the 3D lofts.

## Motor Reference

The authoritative motor source is the uploaded XING2 STEP file configured in `config/needletail.yaml`.

OpenSCAD cannot import STEP directly. The intended path is:

```text
XING2 1404 STEP -> CadQuery/FreeCAD conversion -> generated/motor/motor_reference.stl -> OpenSCAD import()
```

Run:

```powershell
python -m pip install -r requirements-step.txt
python scripts/convert_motor_step.py --config config/needletail.yaml
```

This helper uses CadQuery when installed. Until `generated/motor/motor_reference.stl` exists, the generated model uses a smooth motor envelope with the configured XING2 principal dimensions.

## Propeller Adapter

The uploaded propeller generator is copied into `external/Propeller+Generator.scad`. `scad/needletail_propeller_adapter.scad` imports it with `use`, which avoids executing the source file's top-level demo render.

The adapter exposes `needletail_propeller(...)` with the baseline 4 x 3 in, two-blade visualization assumptions. This geometry is not a faithful Nazgul T4030 blade scan.

## CFD Export

When Manifold3D is installed, `generated/mesh/needletail_cfd_clean.stl` is exported as a single watertight mesh boolean union of the fuselage, wings, wing-pod blends, pods, and configured CFD wall motor bodies. The validation report records `mesh_boolean_union_performed`.

This is still a mesh boolean, not a native STEP/OpenCascade solid. For later manufacturing splits and high-end CAD exchange, add a CadQuery/build123d solid backend.

## OpenFOAM Case

The generator also writes an OpenFOAM external-flow case to `generated/openfoam/`.

The OpenFOAM wall surface is SI-scaled:

```text
generated/openfoam/constant/triSurface/needletail_wall_m.stl
```

The default case models forward flight at 20 m/s. Because the aircraft coordinate system uses +X as forward, the stationary-body freestream velocity is `(-20 0 0)` m/s.

Run from `generated/openfoam/` in an OpenFOAM shell:

```bash
surfaceFeatureExtract
blockMesh
snappyHexMesh -overwrite
checkMesh
simpleFoam
```

Propeller display geometry is excluded from the OpenFOAM wall STL. Model propellers separately with an actuator disk, MRF, or AMI setup.

## CFD Optimizer

The optimizer replaces fixed hand-written CFD variants with a resumable Optuna study. It samples normalized geometry variables, writes a candidate YAML, runs fast geometry and packaging checks, then runs OpenFOAM only for feasible candidates.

Install the optimization dependencies:

```powershell
python -m pip install -r requirements-optimization.txt
```

Run a high-speed single-point study:

```powershell
python scripts/optimize_cfd.py --trials 30
```

Study outputs are written under `generated/optimization/study_001/`:

- `study.db`: resumable Optuna SQLite storage.
- `study_manifest.json`: exact config/search/constraint/mesh inputs.
- `trial_####_<hash>/`: candidate config, geometry, OpenFOAM case, validation, and trial result.
- `summary.json`, `summary.csv`, `report.md`: rolling study reports.
- `best/`: snapshots of the current best candidate config and trial result.

The default sampler is `auto`: it uses Optuna's Gaussian-process sampler when `scipy` and `torch` are available, and falls back to TPE otherwise. Use `--sampler gp`, `--sampler tpe`, or `--sampler random` to force a mode.

For a local smoke test that does not run OpenFOAM, use:

```powershell
python scripts/optimize_cfd.py --trials 2 --skip-openfoam --sampler random --output-root generated/optimization/smoke
```

`--skip-openfoam` uses a geometry proxy objective only. It is useful for checking candidate generation and constraints, not for aerodynamic ranking.
