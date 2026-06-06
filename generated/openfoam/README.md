# NeedleTail OpenFOAM case

Steady incompressible external-flow setup for `simpleFoam`.

- Aircraft body axes: +X is forward.
- Aircraft motion: +X at 20 m/s.
- Stationary-body freestream used by the case: (-20 0 0) m/s.
- Characteristic length: 0.285 m.
- Reynolds number by length: 380000.
- Reference area for forceCoeffs: 0.015 m^2.
- CFD wall STL: `constant/triSurface/needletail_wall_m.stl`.
- Propeller visuals are excluded from this wall surface; use actuator disk, MRF, or AMI separately.

Run from this directory in an OpenFOAM shell:

```bash
surfaceFeatures
blockMesh
snappyHexMesh -overwrite
checkMesh
simpleFoam
foamToVTK -latestTime -nearCellValue -fields '(p U)' -useTimeName
```
