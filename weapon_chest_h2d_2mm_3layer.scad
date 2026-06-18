/*
  Parametric cosplay-weapon chest shell for FreeCAD + LaserLap
  -------------------------------------------------------------
  Workflow:
    1. Open this .scad in FreeCAD's OpenSCAD workbench
    2. Import as OpenSCAD geometry
    3. If needed, explode compound so each plate is selectable
    4. Select solids and run LaserLap_Create

  This version models a fully closed box, then splits the walls with a
  horizontal seam (default: 1 inch down from top) to form:
    - Lower body
    - Upper lid band + top panel

  The two assemblies are intended to be connected later with rear hinges.
*/

// ----------------------------
// Units and material
// ----------------------------
inch = 25.4;
material_thickness = 2.0; // plywood thickness per layer (mm)
wall_layers = 3;          // requested: 3 layers
wall_t = material_thickness * wall_layers; // finished wall thickness = 6mm

// ----------------------------
// Requested inside dimensions
// ----------------------------
inside_width_in = 21.0;
inside_depth_in = 10.5;
inside_height_in = 8.0;

inside_x = inside_width_in * inch;  // 533.4 mm
inside_y = inside_depth_in * inch;  // 266.7 mm
inside_z = inside_height_in * inch; // 203.2 mm

// ----------------------------
// Build options
// ----------------------------
include_bottom_panel = true;
include_top_panel = true;

// Create a "lid cut" all around the box walls.
// true  -> lid band + body are separate at the seam
// false -> continuous full-height walls (no seam split)
make_lid_split = true;
lid_cut_drop_in = 1.0;     // requested: cut 1" down from the top

// Optional extra standalone lid blank (normally off)
include_lid_panel_blank = false;

// Optional internal vertical dividers (for weapon organization)
divider_count = 0;         // set >0 to add T-joint dividers
divider_end_clearance = 60;

// Keep optional standalone lid blank away from body so it creates no joints
lid_offset_x_extra = 4 * wall_t;

// ----------------------------
// Derived dimensions
// ----------------------------
// True outer box dimensions
outer_x = inside_x + 2 * wall_t;
outer_y = inside_y + 2 * wall_t;
outer_z = inside_z + 2 * wall_t;
half_t = wall_t / 2;

lid_cut_drop = lid_cut_drop_in * inch;
lid_split_z = outer_z - lid_cut_drop;

assert(!make_lid_split || (lid_cut_drop > wall_t),
       "lid_cut_drop_in is too small for this wall thickness");
assert(!make_lid_split || (lid_split_z > wall_t),
       "lid_cut_drop_in is too large for this chest height");

lower_wall_h = make_lid_split ? lid_split_z : outer_z;
upper_wall_h = make_lid_split ? (outer_z - lid_split_z) : 0;

echo(str("Inside (mm): ", inside_x, " x ", inside_y, " x ", inside_z));
echo(str("Wall thickness (mm): ", wall_t));
echo(str("Approx outer envelope (mm): ", outer_x, " x ", outer_y, " x ", outer_z));
if (make_lid_split) {
  echo(str("Lid seam drop (mm): ", lid_cut_drop));
  echo(str("Body wall height (mm): ", lower_wall_h));
  echo(str("Lid band height (mm): ", upper_wall_h));
}

// ----------------------------
// Panel solids
// ----------------------------
module front_wall(z0, h) {
  translate([0, 0, z0]) cube([outer_x, wall_t, h]);
}

module back_wall(z0, h) {
  translate([0, outer_y - wall_t, z0]) cube([outer_x, wall_t, h]);
}

module left_wall(z0, h) {
  translate([0, 0, z0]) cube([wall_t, outer_y, h]);
}

module right_wall(z0, h) {
  translate([outer_x - wall_t, 0, z0]) cube([wall_t, outer_y, h]);
}

module bottom_panel() {
  translate([0, 0, 0]) cube([outer_x, outer_y, wall_t]);
}

module top_panel() {
  translate([0, 0, outer_z - wall_t]) cube([outer_x, outer_y, wall_t]);
}

module lid_panel_blank() {
  translate([outer_x + lid_offset_x_extra, 0, 0]) cube([outer_x, outer_y, wall_t]);
}

module interior_divider(index, count, z0, h) {
  usable_x = inside_x - 2 * divider_end_clearance;
  x_center = wall_t + divider_end_clearance + usable_x * (index + 1) / (count + 1);
  translate([x_center - half_t, 0, z0]) cube([wall_t, outer_y, h]);
}

// ----------------------------
// Output geometry (top-level solids)
// ----------------------------
// Lower body walls
front_wall(0, lower_wall_h);
back_wall(0, lower_wall_h);
left_wall(0, lower_wall_h);
right_wall(0, lower_wall_h);

if (include_bottom_panel) bottom_panel();

// Upper lid band walls (separate from body at seam)
if (make_lid_split) front_wall(lid_split_z, upper_wall_h);
if (make_lid_split) back_wall(lid_split_z, upper_wall_h);
if (make_lid_split) left_wall(lid_split_z, upper_wall_h);
if (make_lid_split) right_wall(lid_split_z, upper_wall_h);

if (include_top_panel) top_panel();
if (include_lid_panel_blank) lid_panel_blank();

if (divider_count > 0) {
  for (i = [0 : divider_count - 1]) {
    interior_divider(i, divider_count, 0, lower_wall_h);
    if (make_lid_split) {
      interior_divider(i, divider_count, lid_split_z, upper_wall_h);
    }
  }
}
