# Veloji Blender Toolkit

Create an editable cycling route with 3D scenery in Blender. Add landmarks, adjust the course and timed segments, then build a map that Veloji can check and load. The project stays on your computer.

**[Download Veloji Maps 0.8.0 for Windows x64](https://github.com/Veloji/BlenderToolkit/releases/tag/v0.8.0)** · [Guide for AI assistants](veloji_maps/guide.md) · [Connect to Veloji MCP](https://mcp.veloji.com/docs)

This release targets Blender 5.3 on Windows x64 with SSE4.1. The add-on works offline. A local AI assistant can use it through a Blender bridge or a background Blender process. Use [the Creator Kit](https://mcp.veloji.com/docs/format) directly if you prefer to create a route without Blender.

How scenery should look and what it may cost is in [the scenery guide](https://mcp.veloji.com/docs/scenery/start.md). Read it before you model. The pages here say how to use the add-on.

## New in 0.8.0: a road that rides well, and lighter maps

- **The edge of the road.** A rider pressed against the edge turns as the route's line does. `v.smooth_route()` takes the kinks out of the line and `v.fit_ride_widths()` fits the ride to the asphalt you drew. A check now names every kink and every step in the width. [Guide](veloji_maps/road.md)
- **Meshes take about half the room**, by themselves. Riders see the same scenery.
- **`v.size_report()`** says what a build weighs and what fills it. **`v.picture_plan(target_mb=500)`** proposes which pictures can be lighter for a map of that size, going by how near riders come to them.
- **Two marks per picture**, saved in your .blend: its detail and its largest side. [Guide](veloji_maps/download-size.md)

**Every map with meshes that you build with 0.8.0 needs Veloji 0.44 or later.** An older app shows the road without these meshes. Maps published before stay as they are.

## The ten materials

Choose a material in **Material Properties → Veloji Material**. [The table](veloji_maps/materials.md) says what each one needs. Three of them:

| In Blender | Key | For |
| --- | --- | --- |
| **Repeating Photo** | `mat.repeat@1` | a seamless photo that tiles over a large surface, with no extra triangles |
| **Baked Shadows** | `mat.baked@1` | the same with a picture of fixed shadows. `v.bake_shadows()` makes it: [guide](veloji_maps/native-surfaces.md) |
| **Fixed Leaves** | `mat.billboard@1` | leaves with sun and shade that you paint. They never turn toward the rider |

**Alpha Cutout** (`mat.foliage@1`) is still there for leaves, needles and other thin shapes that the app should light. Give the mesh a first UV map (UV0) and link one sRGB RGBA image at **Photo**, a straight-alpha PNG up to 2048 × 2048 pixels. Material Preview shows both sides and hides pixels below 0.30 alpha.

**Mesh levels** let a lighter mesh that you made take over far away. [Read when to use them](veloji_maps/mesh-lods.md), because riders see a change near the road.

**Check the riders' app before you share a map.** They need Veloji 0.44 or later for any map with meshes from this add-on. Installing the add-on does not update the game.

## Install

Use Python 3.11 or newer. Python 3.13 is the tested Windows version. Open [Veloji's verification page](https://veloji.com/routes#creator-release) on the website. Use its command to fetch the installer from this release and verify its SHA-256 before running it. The installer checks the Creator Kit and optional Blender extension with one public key. Both signatures are Base64 on the website. The GitHub ZIP signature is also available as the same bytes in binary form for manual verification.

Use Python 3.13 and OpenSSL or Git for Windows. Choose one of the following options in a fresh directory. The installer refuses to overwrite a previous installation.

- `python -I -B setup_veloji.py VelojiTools` downloads, verifies and unpacks Creator Kit 1.8.0.
- Add `--scenery` to also download and verify Veloji Maps 0.8.0. In Blender 5.3 choose **Edit → Preferences → Get Extensions → menu → Install from Disk** and select the verified extension ZIP intact.
- For a fresh test instead, use `python -I -B setup_veloji.py VelojiTest --blender "C:/Program Files/Blender Foundation/Blender 5.3/blender.exe"`. This installs the extension in a new local profile. Keep the two printed environment variables active for each Blender invocation. Leave out `--factory-startup` so Blender loads the extension.

GitHub's source archives omit the texture encoder. Use the signed Windows x64 ZIP to install the extension. SHA-256 `6a8f3af86359ec36a4ae87ea6d8c656c72e23b38ffb99897fd8db3c881704823`.

## Make an editable route

Read the [Blender guide](veloji_maps/guide.md) for authoring, checks and recording a verified revision. The [Creator Kit upload guide](https://mcp.veloji.com/docs/format/upload.md) covers transfer through Veloji MCP. Preserve the .blend file and linked assets for edits.

## Test a local build on Quest

[Quest testing guide for headset owners and AI agents](QUEST.md)

Start with [the owner and agent checklist](veloji_maps/guide.md#quest-setup) or call
`v.guide("quest-setup")` inside Blender. In the Veloji sidebar use **Test on Quest** for a solo ride
or **Benchmark** for four timed sections. Remove the headset before Benchmark. It moves the camera.
Both require the ordinary Veloji Store update with Creator support, a USB data cable, Developer Mode
and an authorized ADB connection. The agent can check readiness with `v.quest_status()`. After a
successful local build, call `v.test_on_quest()` or `v.benchmark()` and poll `v.quest_job()`.
The add-on cannot join a match, control an existing game, install an APK or publish a map.

## Wall facades

In Edit Mode, select the upright rectangular wall faces of one static mesh in `VLJ_Scenery`.
Return to Object Mode. Open **3D Viewport → Veloji → Map Selected Walls** to review the count and
area, choose a style and tint, and apply. Faces need level bases. Leave roofs unselected and assign
their materials first. Finish modifiers and apply any intended scaling before mapping.

```python
import veloji_maps as v
options = dict(kind="apartments", seed=.35, colour=[.62, .48, .33, 1.])
preview = v.prepare_facades("Block", **options)
assert preview["ok"], preview
result = v.prepare_facades("Block", **options, apply=True)
assert result["ok"], result
```

The six styles, numbered 0–5, are `house`, `apartments`, `shops`, `offices`, `industrial` and `blank`.
Use linear RGBA and a seed in 0..1. Apply assigns `mat.building@1`, flat face normals and the corner
attribute `Color`. It overwrites the first three UV maps for selected faces and retains other faces.
Other objects sharing the original mesh stay unchanged. Set the first three layers to
`(s,1-h)`, `(kind,1-seed)`, `(L,1-H)` in Blender if mapping by hand. The writer flips V for the client.
Here s and h are local distances from the lower left of the wall, L and H its width and height in metres.
Remap after resizing. Material Preview shows the tint. Check procedural details on the client.

## Ground textures and offline Repeat

For a photo that tiles use **Repeating Photo** or **Baked Shadows**. Use this section for tiles with a water mask.

The game clamps `mat.ground@1` UV0 to 0..1. Its alpha carries the water mask. Use zero for dry
ground and one for water. Extend edge pixels into gutters between atlas islands so reduced mip
levels sample the right colours. For surfaces that need a tiled texture, start with a single static
mesh in `VLJ_Scenery` with triangles or quads, a single UV map and one ground material with its
linked `veloji:photo` image. Set the image to Flat and Repeat, leave its Vector input unconnected
and bake any mapping into UV0 first.

1. Review the projected geometry in **Veloji → Repeat Ground Offline** or call
   `v.repeat_ground("Hill")`. Check the vertex and triangle counts before applying.
2. Confirm in the dialog or call `v.repeat_ground("Hill", apply=True)`. The helper splits triangles
   on integer UV boundaries. The exported mesh keeps the name. The original is hidden outside
   the export collection. UVs already inside 0..1 require no change. The default `max_vertices`
   is 180000. The API accepts a limit from 3 to 262144.
3. Save and rebuild. Check for seams at reduced mip levels, particularly on oblique surfaces.
   Offline Repeat costs geometry and cannot reproduce every filtering detail of a wrapping sampler.

## Choose texture resolution

Use **2K by default** for mountain slopes, terrain and road surfaces that fill the rider’s view
when source detail and memory allow. Fit the image within 2048 pixels on the long side and keep
its aspect ratio. A 4096 × 2048 source becomes 2048 × 1024. Keep a smaller original at its native
size. Never upscale. Use 1K or less for secondary surfaces. Reserve 4K for exceptional detail
that stays visible on the ride and fits the budget.

Prepare the linked file at the chosen dimensions, or mark the picture's largest side in the Veloji Material panel: your file stays as it is. At ASTC 6×6
a square 2K image with all mip levels takes about 2.4 MiB of compressed texture data. A 4K image
takes about 9.5 MiB. Check the combined cost of surfaces visible together.

- **Distant slopes.** A mountain can fill the view from far away. Keep its broad rock and
  vegetation patterns with UV0 and an sRGB photo on `mat.ground@1`. The exporter generates the full mip chain.
  Reserve `mat.far@1` for shapes that only need silhouette and vertex colour.
- **Mesh LOD and mipmaps.** Mesh LOD changes geometric detail. Mipmaps filter texture detail
  as coverage shrinks. Simplify the geometry in Blender and keep the photo. The client handles filtering.
- **Walls.** Use `mat.building@1` and **Map Selected Walls** for procedural windows without
  modelling individual panes. Keep geometry for features that affect the silhouette.
- **Grass and sky.** For grass cards use Alpha Cutout with straight alpha, sRGB and up to
  2048 pixels per side. The exporter uses ASTC 4×4 with mipmaps for these cards. Sky images
  are encoded automatically as a single ASTC 6×6 level.

No 1K versus 2K trial is required. If you need a comparison, use [the Quest checklist](QUEST.md#check-surface-detail).
Remove the headset before running **Benchmark**.

## Build from source

Check out the release tag. The [encoder pin](veloji_maps/vendor/velojimaps_visual/bin/ASTCENC.json) records the source, version and checksums for Arm’s texture encoder. Obtain the original [Windows x64 archive from Arm](https://github.com/ARM-software/astc-encoder/releases/tag/5.7.1) separately. With Python 3.13 run the command below. It checks both the archive and encoder, packages the extension and prints its SHA-256. ZIP compression may differ between Python builds. Only the exact release bytes match the supplied signature.

```sh
python -I -B build.py PATH_TO/astcenc-5.7.1-windows-x64.zip
```

## Licences

The Python extension and its bundled Veloji source are licensed under [GPL-3.0-or-later](LICENSE). The release includes the unmodified Arm ASTC encoder 5.7.1, distributed under [Apache-2.0](veloji_maps/licenses/astcenc.txt). The encoder binary is absent from the source tree.

