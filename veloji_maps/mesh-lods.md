# Hand-made mesh levels

Riders need app 0.42 or later. An older app drops the whole scenery of a pack with mesh levels, so check
what riders have before publishing. Riders see a switch near the road: give levels only to what always
stays far away and read the scenery guide, chapter distance, first. No geometry is generated or
simplified by this tool. Save the editable project before changing groups.

## Prepare a replacement

Author a lower-detail mesh at the same world location in VLJ_Scenery. Keep unique object
names and veloji_name values. Use the same Blender materials, including UV conventions. Keep the UV1
layout of baked shadows. v.native_repeat() and v.bake_shadows() work on base meshes only: they give the
new material to the levels that can take it, and notices in the result say what the others need.
Preserve boundaries, road coverage, normals and the skyline. For terrain pin the shared
border vertices. For trees keep branches attached and crowns fixed.

In Object Mode select the alternate, then the active base mesh. In the Veloji sidebar open
Set Mesh Level and set From (m). The tool replaces the entire base group. For an
agent: review the plan before applying it, especially baseObjects and group.

    import veloji_maps as v
    plan = v.set_mesh_lod("Far wood", "Far wood light", 900)
    assert plan["ok"] and not plan["applied"], plan
    result = v.set_mesh_lod("Far wood", "Far wood light", 900, apply=True)
    assert result["ok"] and result["applied"], result

Repeat the call for the same pair with a different distance to edit it. Use 0 to detach
the alternate. It then exports as a separate ordinary mesh. Move the detached object outside
VLJ_Scenery to exclude it. Hiding an object only changes its Blender visibility. Inspect one
level at a time in Blender. Use v.validate() and v.build_project(path), poll v.build_status(job),
and check geometry and budget again after every edit.

For a read-only check on a saved file, run these commands with the add-on enabled.

    blender -b --command veloji guide '{"topic":"mesh-lods"}'
    blender -b park.blend --command veloji set_mesh_lod '{"base":"Far wood","alternate":"Far wood light","from_m":900}'

The second command previews the assignment. To persist changes, apply and save in the same
Blender session. Keep the original file for clients that only support the base mesh.

## Choose a distance

A larger change to the silhouette or a larger object usually needs a later switch. Estimate
the projected error from the largest visible world-space deviation at the intended scale.
In a perspective view, doubling the viewing distance roughly halves the error in pixels.
For a first estimate, multiply the largest silhouette shift in metres by the focal length
in pixels, then divide by the allowed error in pixels. With an illustrative focal length
of 1000 pixels, a 5 cm shift subtends about one pixel at 50 m. This estimate uses depth
to the actual feature. The client uses the sphere edge, so check the result in motion.
Each material switches using its own bounds. Keep adjacent edges aligned across all levels.
Inspect both directions of travel, from both edges of the rideable strip. Look for changes
in outline, seams, shading or apparent height. Move the switch farther out or improve the
alternate if it is noticeable. Riders noticed switches of tree trunks at 48 m and of ground at 85 m.
Keep a single mesh when even a distant switch would be distracting.

The app measures distance from the eye to the nearest edge of the base bounding sphere.
A large group can stay detailed for longer. Keep groups compact. The return to a finer level
uses a 5% margin, so a 900 m switch returns near 855 m. A level must finish loading before it
can replace the base. Allow space for every level in the pack and in memory.

## Direct editing

Each participating object shares veloji_group with the base. Use integer veloji_lod_from_mm
in millimetres. Zero or absent means base. Supply up to three distinct positive distances,
strictly below veloji_draw_mm when specified. For manual groups, all objects at one distance
form a single replacement. Each level must cover the whole group with exactly the same set of
materials. The exporter writes one chain per material with a common placement for all levels.
Only the base defines ground, veloji_need_mm route ranges and veloji_draw_mm draw distance.
These switches do not extend draw distance or change texture mipmaps or splat levels.
