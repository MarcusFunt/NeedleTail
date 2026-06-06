// NeedleTail adapter for the uploaded Propeller Generator.
//
// Source file copied into external/Propeller+Generator.scad
// Author: Jason Koolman, based on Alex Matulich's 2022 work.
// License: CC BY-NC-SA 4.0, preserved from the source file.
//
// This adapter imports only modules/functions from the source with `use`, so the
// source file's top-level `color(Color) generate();` demo render is not executed.

use <../external/Propeller+Generator.scad>

module needletail_propeller(
  blades=2,
  diameter=101.6,
  direction=1,
  hub_diameter=14,
  hub_height=7,
  pitch=76.2,
  chord_fraction=0.22,
  ellipse_length_fraction=1.15,
  centerline=1.0,
  sweep=0,
  trailing_edge_thickness=0.35,
  fairing=0,
  naca_root=4412,
  naca_mid=2410,
  naca_tip=0010,
  root_transition=0.33,
  preview=true
) {
  profile_points = preview ? 24 : 72;
  slice_count = preview ? 24 : 72;
  union() {
    propeller(
      blades=blades,
      propdia=diameter,
      hubdia=hub_diameter,
      bladepitch=pitch,
      maxchordfrac=chord_fraction,
      hublen=hub_height,
      elenfrac=ellipse_length_fraction,
      dir=direction,
      centerline=centerline,
      angle_sweep=sweep,
      te_thickness=trailing_edge_thickness,
      fairing=fairing,
      naca_root=naca_root,
      naca_mid=naca_mid,
      naca_tip=naca_tip,
      pitch_mode="constant",
      pitch_tip=pitch,
      root_transition=root_transition,
      profilepoints=profile_points,
      slices=slice_count
    );
    cylinder(h=hub_height, d=hub_diameter, center=false, $fn=48);
  }
}
