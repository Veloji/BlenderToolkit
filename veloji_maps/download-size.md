# What a build weighs, and how to make it smaller

Riders download a map before their first ride. In most maps pictures are the largest part. Look first, then change
what the report names. Nothing here touches the route, its segments or their leaderboards.

Everything goes through the add-on. It packs the map by itself, and what you decide is a mark saved in the .blend that
every later build follows. Never shrink source pictures or built files with a tool of your own.

## Look

`v.build_status(job)` ends a build with its size and its three largest things. `v.size_report()` tells more about the last
build, or `v.size_report(folder)` about another build folder:

- `totalMb`, `beforeStartMb` and `whileRidingMb`: only splats far along the route can come while riding.
- `byKindMb`: pictures, meshes, splats, index and route.
- The twelve largest pictures and meshes, by your names for them. `blocks` is how finely a picture is stored.
  `copies` counts meshes that share one file. It is stored once.
- `littleShown`: pictures of which the meshes show less than a quarter.
- `hints`: what would help most in this map.

The names stay on this computer, in the .veloji folder. A pack does not carry them.

## What the add-on does by itself

- It packs every mesh, about half the size of older add-ons. The app shows the same.
- It leaves out what the app cannot show, such as the parts of a photo, a cutout or baked shadows that no mesh uses.
  A blank part still fills headset memory. For a picture in `littleShown`, crop the source and scale the UVs to match.
- It stores a picture or a mesh that is used many times once.

## Mark one picture

Two marks, in the Veloji Material panel or by the image's name in Blender. Each is saved with the image, for every link to
the same file or to a copy of it. The next build encodes only that picture again. Every app reads them all, and your own
file never changes. A picture linked from another .blend is marked there. If this file has a copy of its own as well, mark
that one here afterwards.

**Detail**, `v.set_picture_detail(image_name, detail)`:

| Detail | Stored as | Size | For |
| --- | --- | --- | --- |
| `fine` | ASTC 4x4 | about 2.2 times normal | small lettering that riders pass closely |
| `normal` | ASTC 6x6 | 1 | everything, unless you choose otherwise |
| `light` | ASTC 8x8 | a little over half | a photo that riders only see from far away |

Leaves always stay at 4x4. Paint, baked shadows and the sky are never stored coarser than 6x6.

**Largest Side**, `v.set_picture_size(image_name, side)`: 256, 512, 1024, 2048 or 4096 pixels, or `None` for the whole
picture. Half the side takes a quarter of the room. Try light first: 2K in light takes about the room of 1.5K in normal,
and keeps its pixels.

Both are a real loss, and beside the source it shows. Do not use them on what riders pass closely.

## Find the pictures that can be lighter

`v.picture_plan()` measures every photo against the route: how many of its texels fill one degree of the view of a
rider at the nearest edge of the ride. From 17 texels per degree light is hard to see. Where a smaller side still leaves 17, it proposes
that too. Each row has the picture, the marks, what they save and the nearest distance.

`v.picture_plan(target_mb=500)` plans for a whole map of that size, from the last build. It takes what shows least first and
stops at the target. Rows with `mayShow` are below 17 texels per degree: look at these on the headset.
`reachesMb` is what the next build should weigh. After an update of the add-on build once first: the next build is
smaller by itself.

`kept` counts the photos it leaves alone, and why. It leaves out paint, shadows, water, and what grows or lies on the
ground. It knows grass and leaves only by the name of the photo, its file, its material or its object, and by their
green. It knows the ground by lying flat, and a lawn or a verge beside the road however small its part of the photo is.
So it can be wrong both ways:

- Read the rows, `offset=12` for the next, before you apply: dry grass or brown leaves called `Atlas 3` may be among them.
  `v.set_picture_detail(name, "normal")` keeps a picture as it is, and every later plan leaves it alone.
- `leftOut` names the photos that a name, their green or a part that lies flat kept out, and `because` says which. Where one
  is a wall called `Oak Door` or a house with its roof, mark it yourself.

It changes nothing until you add `apply=True`. That marks all of them and answers with those that show most first. Then
build, and look with `v.test_on_quest()`. `v.set_picture_size(name, None)` and `v.set_picture_detail(name, "normal")` take
one back for good. `None` for the detail too lets the plan propose it again.

A photo that repeats over a wall needs only its one tile. See `v.guide("native-surfaces")`.
Do not trade the quality of grass or of the ground beside the road for size.

## Meshes and splats

Remove faces that no rider can see: undersides, backs and rooms behind closed walls. Use fewer triangles in the largest
meshes of the report. A mesh level for the distance (`v.guide("mesh-lods")`) makes a map draw faster, and its download larger.
Give splat blocks far from the road fewer splats.
