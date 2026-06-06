# NeedleTail CFD design loop

Coarse OpenFOAM 13 external-flow screening comparison at 20 m/s. These runs are useful only for catching large geometry regressions and choosing candidates for a proper validation run; do not treat the drag deltas as validated aerodynamic performance.

| Iteration | Variant | Cd tail mean | Drag N | Cl tail mean | Cells | Wall patch faces | Quality warning | Note |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- | --- |
| 0 | iter00_baseline | 0.15830 | 0.582 | 0.02057 | 35860 | 416 | screening mesh: low cell count; screening mesh: low wall-patch face count | Original NeedleTail geometry with exposed motor-front caps. |
| 1 | iter01_motor_fairings | 0.14026 | 0.515 | 0.00776 | 35860 | 416 | screening mesh: low cell count; screening mesh: low wall-patch face count | Added short spinner-like fairings ahead of all four motor bell faces. |
| 2 | iter02_slim_fuselage | 0.13665 | 0.502 | 0.02725 | 35880 | 420 | screening mesh: low cell count; screening mesh: low wall-patch face count | Kept the motor fairings and slimmed the fuselage cross-section with a longer nose taper. |
| 3 | iter03_trimmed_arms_pods | 0.09307 | 0.342 | 0.00816 | 36236 | 408 | screening mesh: low cell count; screening mesh: low wall-patch face count | Kept the slimmer fuselage, then reduced arm thickness/chord and reshaped pods into longer motor cowlings. |

## First-to-last comparison

- Cd tail mean: 0.158298 -> 0.093065 (41.21% lower).
- Drag at 20 m/s: 0.5817 N -> 0.3420 N (41.21% lower).
