# The ten materials

Choose one in **Material Properties → Veloji Material** or with `v.set_material(mat.name, key, params)`.
Images are linked files in nodes labelled `veloji:<slot>`. `v.validate()` says what is missing. Which material
suits what, and how the app lights it, is in the scenery guide, chapter headset.

| Key | App | Use | What the mesh needs |
| --- | --- | --- | --- |
| `mat.plain@1` | 0.40 | one flat colour | nothing. Params `colour` and `roughness` |
| `mat.road@1` | 0.40 | asphalt | UV0. `paint` is optional (linear, 4096) |
| `mat.concrete@1` | 0.40 | concrete | UV0. `paint` is optional (linear, 4096) |
| `mat.ground@1` | 0.40 | one photo, not tiling | UV0 in 0..1, `photo` (sRGB, 8192). Its alpha is water, 0 is dry |
| `mat.building@1` | 0.40 | walls with drawn windows | `v.prepare_facades()` writes UV0 to UV2 and `Color` |
| `mat.far@1` | 0.40 | far shapes, water | `Color`: linear RGB, alpha is gloss |
| `mat.foliage@1` | 0.41 | cutout, lit by the app | UV0, `photo` with alpha (sRGB, 2048) |
| `mat.repeat@1` | 0.42 | a tiling photo | UV0, `photo` (sRGB, 8192). See `v.native_repeat()` |
| `mat.baked@1` | 0.42 | a tiling photo and baked shadows | UV0, UV1 in 0..1, `photo` (8192), `shadow` (4096). See `v.bake_shadows()` |
| `mat.billboard@1` | 0.42 | leaves with your own light, fixed | UV0, `photo` with alpha (sRGB, 2048), `Color` for the light |

App is the version that brought the material. A map with meshes needs app 0.44 or later: an older app shows the road
without these meshes.
Blender's preview shows photos, painted colours and cutouts. Asphalt and concrete are one flat colour there: the
app draws their grain, and windows on walls. If the dry parts of a ground photo look black in Blender, set the image's Alpha to Channel Packed:
the export is the same.
Sizes are the most pixels a side. A file must also fit 32 MiB raw and 16 MiB stored.

## Fixed leaves

**Fixed Leaves** (`mat.billboard@1`) draws a cutout photo on both sides and never turns toward the rider,
whatever its name says. Model the real, bent boughs in place. The add-on writes the zero offsets that keep
them still, so other UV maps on the mesh do no harm.

The app does not light this material. It draws photo x `Color` x 1.25 in linear light, then the haze.
Paint sun and shade into a colour attribute named `Color` (vertex or face corner). 0.8 (204 of 255)
leaves the photo unchanged, 1.0 is a quarter brighter. Without `Color`, or where nobody painted (all four
channels 0), the photo is unchanged. The alpha of `Color` is not used: only the photo's alpha cuts, below 0.30.
Before 0.7.0 **Map Selected Walls** painted the rest of a mesh white. If a house was mapped with an older version,
set `Color` on its leaves to 0.8 or to zero.

```python
import bpy, veloji_maps as v
mat = bpy.data.materials.new("Oak leaves")
assert v.set_material(mat.name, "mat.billboard@1", {})["ok"]
photo = next(n for n in mat.node_tree.nodes if n.label == "veloji:photo")
photo.image = bpy.data.images.load(bpy.path.abspath("//textures/oak.png"))
photo.image.filepath = "//textures/oak.png"
mesh = bpy.data.objects["Oak crown"].data
mesh.materials.clear()
mesh.materials.append(mat)
light = mesh.color_attributes.get("Color") or mesh.color_attributes.new("Color", "FLOAT_COLOR", "CORNER")
for corner in light.data:
    corner.color = (0.8, 0.8, 0.8, 1.0)   # less in the crown's shade, more in the sun
```

Colours in `color` are linear. Blender's preview shows the same photo, light and cutoff, but EEVEE draws a mesh
without `Color` black. The game does not. Leaves cast shadows in `v.bake_shadows()` like any cutout.
