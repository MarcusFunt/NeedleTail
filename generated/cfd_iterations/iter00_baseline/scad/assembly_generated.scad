// Generated NeedleTail OpenSCAD assembly.
// Open generated/scad/assembly_generated.scad or scad/NeedleTail.scad in OpenSCAD.
include <parameters_generated.scad>
include <fuselage_mesh_generated.scad>
include <wing_mesh_generated.scad>
include <pod_mesh_generated.scad>
include <motor_envelope_generated.scad>
use <../../scad/needletail_propeller_adapter.scad>

show_axes = false;
show_motors = true;
show_propeller_discs = false;
show_generated_propellers = true;
propeller_preview = true;

module needletail_axes(len=70) {
  color("red") rotate([0, 90, 0]) cylinder(h=len, d=0.8, center=false);
  color("green") rotate([-90, 0, 0]) cylinder(h=len, d=0.8, center=false);
  color("blue") cylinder(h=len, d=0.8, center=false);
}

module needletail_outer_mold_line() {
  union() {
    color("#686b63") needletail_fuselage();
    color("#5d6159") needletail_wings();
    color("#656860") needletail_pods();
  }
}

module needletail_propeller_disc(pos, diameter) {
  translate(pos)
    color([0.2, 0.55, 1.0, 0.18])
      rotate([0, 90, 0])
        cylinder(h=0.55, d=diameter, center=true, $fn=96);
}

module needletail_generated_propeller(pos, direction) {
  translate(pos)
    rotate([0, 90, 0])
      color([0.24, 0.86, 0.34, 0.52])
        needletail_propeller(
          blades=needletail_propeller_blades,
          diameter=needletail_propeller_diameter,
          direction=direction,
          hub_diameter=needletail_propeller_hub_diameter,
          hub_height=needletail_propeller_hub_height,
          pitch=needletail_propeller_pitch,
          chord_fraction=needletail_propeller_chord_fraction,
          ellipse_length_fraction=needletail_propeller_ellipse_length_fraction,
          naca_root=needletail_propeller_root_naca,
          naca_mid=needletail_propeller_mid_naca,
          naca_tip=needletail_propeller_tip_naca,
          trailing_edge_thickness=needletail_propeller_te_thickness,
          preview=propeller_preview
        );
}

module needletail_motor_references() {
  for (i = [0 : len(needletail_motor_mounting_face_positions) - 1])
    translate(needletail_motor_mounting_face_positions[i])
      import(needletail_motor_reference_stl, convexity=10);
}

module needletail_vehicle() {
  if (show_axes) needletail_axes();
  needletail_outer_mold_line();
  if (show_motors)
    color("#25282c")
      if (needletail_motor_mode == "accurate")
        needletail_motor_references();
      else
        needletail_motor_envelopes();
  if (show_propeller_discs)
    for (i = [0 : len(needletail_propeller_positions) - 1])
      needletail_propeller_disc(needletail_propeller_positions[i], needletail_propeller_diameter);
  if (show_generated_propellers)
    for (i = [0 : len(needletail_propeller_positions) - 1])
      needletail_generated_propeller(needletail_propeller_positions[i], needletail_propeller_directions[i]);
}

needletail_vehicle();
