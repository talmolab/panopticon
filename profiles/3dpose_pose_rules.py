"""Pose rules for the 3dpose rig.

profiles/3dpose.yaml names this file in closed_loop.pose_rules, so every rule
here is offered in the zone editor's Counts when list, beside the built-in
"Body centre in zone" and "Nose in zone". A rule says whether a tracked
animal counts for a zone, and a zone turns on once an animal has counted in
enter_updates tracked frames in a row. docs/CLOSED_LOOP.md, under "Pose
rules", says how to write one and how to try it on a recording first.

The rig's model gives these 25 nodes, in the camera's full-resolution pixels
with y pointing down: nose, head, neck, tti, t0, t1, t2, r_ear, l_ear,
r_shoulder, l_shoulder, r_fpaw, l_fpaw, r_haunch, l_haunch, r_bpaw, l_bpaw,
mouth, tail_tip, trunk, r_elbow, l_elbow, r_knee, l_knee, body_center.

There are no rules here yet. A rule looks like this:

    @pose_rule("Stretched out in zone", nodes=("nose", "tti"))
    def stretched_out(animal, zone):
        nose, tail_base = animal.point("nose"), animal.point("tti")
        return (zone.contains(animal.x, animal.y)
                and distance(nose, tail_base) > 150)
"""
from gui_app.pose_rules import (angle_deg, distance,  # noqa: F401
                                heading_deg, pose_rule)
