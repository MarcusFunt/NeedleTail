from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import vtk


IMAGE_SIZE = (1280, 900)


def latest_time_suffix(vtk_dir: Path) -> str:
    candidates = sorted(vtk_dir.glob("openfoam_*.vtk"))
    if not candidates:
        raise FileNotFoundError(f"No foamToVTK volume files found in {vtk_dir}")

    def key(path: Path) -> tuple[int, float | str]:
        suffix = path.stem.removeprefix("openfoam_")
        try:
            return (0, float(suffix))
        except ValueError:
            return (1, suffix)

    return max(candidates, key=key).stem.removeprefix("openfoam_")


def read_dataset(path: Path):
    reader = vtk.vtkDataSetReader()
    reader.SetFileName(str(path))
    reader.ReadAllScalarsOn()
    reader.ReadAllVectorsOn()
    reader.Update()
    output = reader.GetOutput()
    if output is None or output.GetNumberOfCells() == 0:
        raise RuntimeError(f"VTK file has no cells: {path}")

    cell_to_point = vtk.vtkCellDataToPointData()
    cell_to_point.SetInputData(output)
    cell_to_point.PassCellDataOn()
    cell_to_point.Update()
    data = cell_to_point.GetOutput()
    add_speed_array(data)
    return data


def add_speed_array(data) -> None:
    point_data = data.GetPointData()
    if point_data.GetArray("U_mag") is not None:
        return
    velocity = point_data.GetArray("U")
    if velocity is None:
        return

    speed = vtk.vtkDoubleArray()
    speed.SetName("U_mag")
    speed.SetNumberOfComponents(1)
    speed.SetNumberOfTuples(data.GetNumberOfPoints())
    for idx in range(data.GetNumberOfPoints()):
        u = velocity.GetTuple(idx)
        speed.SetValue(idx, math.sqrt(sum(float(component) ** 2 for component in u[:3])))
    point_data.AddArray(speed)


def scalar_range(data, array_name: str) -> tuple[float, float]:
    array = data.GetPointData().GetArray(array_name)
    if array is None:
        raise KeyError(f"Point array {array_name!r} not found")
    low, high = array.GetRange()
    if not math.isfinite(low) or not math.isfinite(high):
        return (0.0, 1.0)
    if abs(high - low) < 1e-12:
        pad = max(abs(high), 1.0) * 0.05
        return (low - pad, high + pad)
    return (float(low), float(high))


def lookup_table() -> vtk.vtkLookupTable:
    lut = vtk.vtkLookupTable()
    lut.SetNumberOfTableValues(256)
    lut.SetHueRange(0.66, 0.0)
    lut.SetSaturationRange(0.86, 0.9)
    lut.SetValueRange(0.78, 1.0)
    lut.Build()
    return lut


def colored_actor(data, array_name: str, color_range: tuple[float, float], opacity: float = 1.0) -> vtk.vtkActor:
    mapper = vtk.vtkDataSetMapper()
    mapper.SetInputData(data)
    mapper.SetScalarModeToUsePointFieldData()
    mapper.SelectColorArray(array_name)
    mapper.SetLookupTable(lookup_table())
    mapper.SetScalarRange(color_range)
    mapper.ScalarVisibilityOn()

    actor = vtk.vtkActor()
    actor.SetMapper(mapper)
    actor.GetProperty().SetOpacity(opacity)
    return actor


def neutral_actor(data, opacity: float = 0.18) -> vtk.vtkActor:
    mapper = vtk.vtkDataSetMapper()
    mapper.SetInputData(data)
    mapper.ScalarVisibilityOff()

    actor = vtk.vtkActor()
    actor.SetMapper(mapper)
    actor.GetProperty().SetColor(0.08, 0.09, 0.1)
    actor.GetProperty().SetOpacity(opacity)
    return actor


def cut_plane(data, origin: tuple[float, float, float], normal: tuple[float, float, float]):
    plane = vtk.vtkPlane()
    plane.SetOrigin(origin)
    plane.SetNormal(normal)

    cutter = vtk.vtkCutter()
    cutter.SetInputData(data)
    cutter.SetCutFunction(plane)
    cutter.Update()

    output = cutter.GetOutput()
    if output is None or output.GetNumberOfCells() == 0:
        raise RuntimeError(f"Cut plane produced no cells at origin={origin}, normal={normal}")
    return output


def bounds_center_span(bounds: tuple[float, float, float, float, float, float]) -> tuple[tuple[float, float, float], float]:
    center = (
        0.5 * (bounds[0] + bounds[1]),
        0.5 * (bounds[2] + bounds[3]),
        0.5 * (bounds[4] + bounds[5]),
    )
    span = max(bounds[1] - bounds[0], bounds[3] - bounds[2], bounds[5] - bounds[4], 1e-6)
    return center, span


def configure_camera(renderer: vtk.vtkRenderer, data, view: str) -> None:
    bounds = data.GetBounds()
    center, span = bounds_center_span(bounds)
    camera = renderer.GetActiveCamera()
    distance = span * 2.4
    if view == "top":
        camera.SetPosition(center[0], center[1], center[2] + distance)
        camera.SetViewUp(0, 1, 0)
        camera.ParallelProjectionOn()
        camera.SetParallelScale(span * 0.58)
    elif view == "side":
        camera.SetPosition(center[0], center[1] - distance, center[2])
        camera.SetViewUp(0, 0, 1)
        camera.ParallelProjectionOn()
        camera.SetParallelScale(span * 0.58)
    else:
        camera.SetPosition(center[0] + span * 1.2, center[1] - span * 1.7, center[2] + span * 1.15)
        camera.SetViewUp(0, 0, 1)
        camera.ParallelProjectionOff()
        camera.SetViewAngle(28)
    camera.SetFocalPoint(*center)
    renderer.ResetCameraClippingRange()


def add_text(renderer: vtk.vtkRenderer, title: str) -> None:
    text = vtk.vtkTextActor()
    text.SetInput(title)
    text.SetPosition(22, IMAGE_SIZE[1] - 44)
    prop = text.GetTextProperty()
    prop.SetFontFamilyToArial()
    prop.SetFontSize(22)
    prop.SetBold(True)
    prop.SetColor(0.08, 0.09, 0.1)
    renderer.AddActor2D(text)


def add_scalar_bar(renderer: vtk.vtkRenderer, title: str, lut: vtk.vtkLookupTable) -> None:
    scalar_bar = vtk.vtkScalarBarActor()
    scalar_bar.SetLookupTable(lut)
    scalar_bar.SetTitle(title)
    scalar_bar.SetNumberOfLabels(5)
    scalar_bar.SetWidth(0.10)
    scalar_bar.SetHeight(0.72)
    scalar_bar.SetPosition(0.875, 0.15)
    scalar_bar.GetTitleTextProperty().SetColor(0.08, 0.09, 0.1)
    scalar_bar.GetLabelTextProperty().SetColor(0.08, 0.09, 0.1)
    scalar_bar.GetTitleTextProperty().SetFontSize(14)
    scalar_bar.GetLabelTextProperty().SetFontSize(12)
    renderer.AddActor2D(scalar_bar)


def render_png(
    data,
    scalar_name: str,
    scalar_title: str,
    title: str,
    view: str,
    output_path: Path,
    overlays: list[vtk.vtkActor] | None = None,
) -> tuple[float, float]:
    color_range = scalar_range(data, scalar_name)
    lut = lookup_table()
    actor = colored_actor(data, scalar_name, color_range)
    actor.GetMapper().SetLookupTable(lut)

    renderer = vtk.vtkRenderer()
    renderer.SetBackground(1.0, 1.0, 1.0)
    renderer.UseFXAAOn()
    renderer.AddActor(actor)
    for overlay in overlays or []:
        renderer.AddActor(overlay)
    add_scalar_bar(renderer, scalar_title, lut)
    add_text(renderer, title)
    configure_camera(renderer, data, view)

    window = vtk.vtkRenderWindow()
    window.SetOffScreenRendering(1)
    window.SetSize(*IMAGE_SIZE)
    window.SetMultiSamples(0)
    window.AddRenderer(renderer)
    window.Render()

    window_to_image = vtk.vtkWindowToImageFilter()
    window_to_image.SetInput(window)
    window_to_image.Update()

    output_path.parent.mkdir(parents=True, exist_ok=True)
    writer = vtk.vtkPNGWriter()
    writer.SetFileName(str(output_path))
    writer.SetInputConnection(window_to_image.GetOutputPort())
    writer.Write()
    return color_range


def render_case(case_dir: Path, output_dir: Path, label: str) -> dict:
    vtk_dir = case_dir / "VTK"
    time_suffix = latest_time_suffix(vtk_dir)
    volume_path = vtk_dir / f"openfoam_{time_suffix}.vtk"
    wall_path = vtk_dir / "needletail_wall" / f"needletail_wall_{time_suffix}.vtk"
    if not wall_path.exists():
        raise FileNotFoundError(f"Wall VTK export not found: {wall_path}")

    wall = read_dataset(wall_path)
    volume = read_dataset(volume_path)
    volume_bounds = volume.GetBounds()
    volume_center, _ = bounds_center_span(volume_bounds)
    z_mid = 0.0 if volume_bounds[4] <= 0.0 <= volume_bounds[5] else volume_center[2]
    y_mid = 0.0 if volume_bounds[2] <= 0.0 <= volume_bounds[3] else volume_center[1]
    top_slice = cut_plane(volume, (volume_center[0], volume_center[1], z_mid), (0, 0, 1))
    side_slice = cut_plane(volume, (volume_center[0], y_mid, volume_center[2]), (0, 1, 0))

    outputs: list[dict] = []

    def add_output(kind: str, path: Path, scalar: str, scalar_title: str, view: str, data, overlays=None) -> None:
        color_range = render_png(data, scalar, scalar_title, f"{label} - {kind}", view, path, overlays)
        outputs.append(
            {
                "kind": kind,
                "file": str(path),
                "scalar": scalar,
                "range": [color_range[0], color_range[1]],
            }
        )

    add_output(
        "wall pressure",
        output_dir / "wall_pressure_perspective.png",
        "p",
        "p",
        "perspective",
        wall,
    )
    add_output(
        "wall near-cell speed",
        output_dir / "wall_speed_perspective.png",
        "U_mag",
        "|U| m/s",
        "perspective",
        wall,
    )
    wall_overlay_top = [neutral_actor(wall, opacity=0.24)]
    wall_overlay_side = [neutral_actor(wall, opacity=0.24)]
    add_output(
        "horizontal midplane speed",
        output_dir / "slice_z0_speed_top.png",
        "U_mag",
        "|U| m/s",
        "top",
        top_slice,
        wall_overlay_top,
    )
    add_output(
        "vertical midplane speed",
        output_dir / "slice_y0_speed_side.png",
        "U_mag",
        "|U| m/s",
        "side",
        side_slice,
        wall_overlay_side,
    )

    manifest = {
        "case_dir": str(case_dir),
        "label": label,
        "time": time_suffix,
        "vtk": {
            "volume": str(volume_path),
            "wall": str(wall_path),
        },
        "images": outputs,
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="Render PNG visualizations from foamToVTK OpenFOAM exports.")
    parser.add_argument("--case-dir", required=True, help="OpenFOAM case directory containing VTK exports.")
    parser.add_argument("--output-dir", required=True, help="Directory for PNG visualization outputs.")
    parser.add_argument("--label", required=True, help="Label to draw on each image.")
    args = parser.parse_args()

    manifest = render_case(Path(args.case_dir), Path(args.output_dir), args.label)
    print(json.dumps({"rendered": len(manifest["images"]), "output_dir": args.output_dir}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
