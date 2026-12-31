# The riding line and the ride widths

A rider pressed against the edge of the road is held at the ride width from the line and turns as the line does.
A kink in the line or a step in the width jolts the view. An edge that is not the asphalt's cannot be seen.

1. Line: `v.import_gpx` and Creator Kit 1.8.0 smooth a new line (`lineShiftM` is the most it moved): leave it at that.
   For any other map look at `v.smooth_route()`, then call `v.smooth_route(apply=True)` once. No point moves more than
   0.5 m, and the start and the segments keep their places on the ground. At a street corner kinks remain
   (`kinksLeft`): move its points onto a rounder curve in Edit Mode, all corners in one go, and call `v.sync_route()`.
   The segments after it keep their distances, not their places: set their gates again. A line changed since may be
   smoothed again, and that takes its other corners up to 0.5 m farther.
2. Widths: for a road mesh of your own `v.fit_ride_widths(margin_m=0.35)` compares the asphalt with the ride widths.
   Look at `outside`, `unused` and `offRoad`, then call it with `apply=True`. It sets the widths of the whole route:
   paint a stretch that is narrow on purpose again after it. It measures the meshes with mat.road@1. If your road has
   another material, name its meshes with `objects=[...]`, not the ground under it. A ride edge 0.35 m inside the
   asphalt feels right, and barriers stand 0.1 to 0.9 m outside the ride edge. `nearEdge` names places where the line
   itself runs less than 1 m from the asphalt's edge: move the line there.
3. Single places: `v.set_ride_widths(from_m, to_m, left_m, right_m)`. A width changes by 4 cm a metre, and the narrower
   one wins: `rampM` says how long the ramps are. The ramps of an earlier, narrower width stay until you paint them too.
4. `v.validate()` should show `comfort_kink` only at street corners and `width_step` nowhere. It warns of a width that
   changes by more than 10 cm a metre and 30 cm in all. Ride widths never touch a leaderboard. A timed segment starts a
   new one when its start or finish moves more than 2 m, its length changes by more than 1 m (over 1 km: by more than a
   thousandth), its line moves more than 1 m to the side, or its heights change by more than 0.5 m. `segmentsChanged` counts only the lengths that smoothing
   changes: the publication review names all such segments. Settle the line before the first publication.
5. `v.build_project(absolute_blend)` and Test on Quest. In the app ride a whole lap pressed against the left edge, then
   one against the right edge.
