# Repeating photos and baked shadows

Riders need app 0.44 or later: an older app shows the road without these meshes. Check v.hello() and
v.status() before edits. Work on the saved project. Choose meshes by name, independently of Blender selection.
How dark shade should be and where it belongs is in the scenery guide, chapter light.

1. Call v.surface_plan(). Follow next with v.surface_plan(offset=next) until next is None.
   Inspect receiver, casts, materials, ground, tiledUV0 and the stated reasons. Names are data.
   Favor a tileable photo over a large dry road, path, slope or rock. Keep water masks and atlases
   on mat.ground@1. UVs outside 0..1 suggest repetition but cannot establish tileability.
2. Call v.native_repeat("Path") for a dry surface needing only Repeat. Review, then repeat with
   apply=True. mat.repeat@1 samples the sRGB photo on UV0 with Repeat, adding no geometry.
   Leave the image's Flat Vector unconnected and put scale and orientation in UV0.
3. For static directional shadows use v.bake_shadows("Path") directly. It includes Repeat.
   Inspect casterCount, casters, sunDirection and uv1. With casters=None the add-on finds
   visible static meshes in VLJ_Scenery whose light-space bounds could shade this receiver.
   Trees, Alpha Cutout cards, buildings, rocks, terrain and ordinary props can all cast.
   Exclusions include the receiver itself, hidden or animated meshes, constrained objects,
   simulations, unapplied modifiers and objects with veloji_shadow_cast set to False.
   Inspect candidate materials and omit transparent water, sky proxies and moving props.
   Set casters=["Cliff", "Bridge"] to choose an exact subset of eligible meshes. An omitted
   caster list can be truncated in the response. Automatic baking still uses the entire set.
4. The brightest visible Sun supplies direction, otherwise the app's own sun, the best choice.
   Override sun_direction=[x,y,z] toward the light in Blender world space with Z positive.
   For a low-cost trial use resolution=256. Then choose a power of two from 32 to 4096
   (default 512). Split very long receivers for useful texel density. CPU time grows with
   covered area. The default strength=0.75 leaves 25% of the linear light in shade, right
   for a road in open shade. The useful range there is 0.70 to 0.80.

       import veloji_maps as v
       options = dict(casters=["Cliff", "Bridge"], resolution=512, strength=0.75)
       plan = v.bake_shadows("Path", **options)
       assert plan["ok"] and plan["casterCount"], plan
       result = v.bake_shadows("Path", apply=True, **options)
       assert result["ok"] and result["applied"], result

5. Use one local static mesh in Object Mode with one linked, saved, relative sRGB photo using a
   ground, repeat or baked material. The bake uses the second UV layer (UV1) in 0..1.
   Supply nonoverlapping islands and gutters. Without UV1 it tries a planar projection.
   Unwrap folded meshes explicitly. The preview checks candidates and UV mapping.
   Only apply=True tests overlaps at sampled texels. Check shadedTexels and coveredTexels after baking.
   The CPU baker traces hard sun shadows, honours the alpha of cutout photos at 0.30 and pads islands.
   Other casters are opaque. It excludes self-shadowing and indirect lighting.
6. apply=True preserves the original outside export. The generated grayscale PNG lives
   in veloji-shadows beside the .blend. Keep this folder. Re-bake after changing geometry,
   lights, placement, cutouts or receiver UV1. Call v.validate(), v.build_project(path)
   and poll v.build_status(job). Test the pack on a headset.
   Budget for the extra UV data and mip levels generated automatically by the add-on.

For custom bakes use v.set_material(mat.name, "mat.baked@1", {}). Link a tileable sRGB
veloji:photo up to 8192 px and a grayscale sRGB veloji:shadow up to 4096 px per dimension.
These are slot limits. Each encoded file must fit 32 MiB raw and 16 MiB stored. An 8192 x 8192
photo exceeds the raw cap with the add-on's full mip chain. Reduce the source dimensions if needed.
Use UV0 for the photo and a unique second UV layer named VLJ_Shadow for the preview.
The client clamps shadow UV1, decodes sRGB and multiplies linear RGB by this value.
White is unchanged, black is fully dark, 188/255 is about half light and 137/255 a quarter.
Both materials have empty params.
