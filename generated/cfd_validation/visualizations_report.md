# OpenFOAM visualization exports

Each case was exported with `foamToVTK -latestTime -nearCellValue -fields '(p U)' -useTimeName` and rendered with VTK offscreen rendering.

| Simulation | VTK volume | Wall pressure | Wall speed | Horizontal speed slice | Vertical speed slice |
| --- | --- | --- | --- | --- | --- |
| final | [openfoam_100.vtk](generated/cfd_validation/final/openfoam/VTK/openfoam_100.vtk) | [PNG](generated/cfd_validation/final/openfoam/visualization/wall_pressure_perspective.png) | [PNG](generated/cfd_validation/final/openfoam/visualization/wall_speed_perspective.png) | [PNG](generated/cfd_validation/final/openfoam/visualization/slice_z0_speed_top.png) | [PNG](generated/cfd_validation/final/openfoam/visualization/slice_y0_speed_side.png) |
