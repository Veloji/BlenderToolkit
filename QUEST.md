# Test a Veloji map on Quest from Blender

Use the **Veloji** sidebar in Blender's 3D Viewport to test a local map over USB. Press **N** to show the sidebar.

| What you want to check | Button | Blender Python |
| --- | --- | --- |
| Ride the map solo and inspect the scenery | **Test on Quest** | `v.test_on_quest()` |
| Measure performance across four sections | **Benchmark** | `v.benchmark()` |

Before measuring, quit Meta Quest Developer Hub on the computer and leave ADB connected. Hub polling can affect frame timing.

**Remove the headset before starting Benchmark and leave it off for the entire run.** The camera moves automatically between sections. Keep the headset awake. Discard the run if it goes to sleep.

The add-on checks the build, copies it to Veloji's local app folder on the headset and reads the result. A later test can reuse a verified copy or replace the previous test copy for this project and headset. Testing creates no upload, draft, group session or recorded activity.

## Set up the computer and headset

1. **Blender.** Use Blender 5.3 with Veloji Maps 0.8.0. For a published release, use the [verified Veloji installer](https://veloji.com/routes#creator-release). If you have a trusted test ZIP for your platform, open **Preferences → Get Extensions**, choose **Install from Disk** from the top-right menu, select the ZIP and enable the extension. Blender includes Python. A local AI bridge is optional.
2. **Veloji.** Install a Store release that supports Creator tests. A map with meshes needs app 0.44 or later: an older app shows the road without these meshes. Open the updated app once, then quit it completely and return to Quest Home. If a compatible Store release is unavailable, wait for the update. Do not sideload an APK.
3. **Android Debug Bridge (ADB).** If USB debugging already works, keep your current setup. The add-on looks for ADB in the Android SDK and on `PATH`. On Windows it also checks Meta Quest Developer Hub. If Blender reports `adb_missing`, see [Troubleshooting](#troubleshooting).
4. **Developer Mode.** If needed, the headset owner should follow [Meta's instructions](https://developers.meta.com/vr/documentation/android-apps/enable-developer-mode/), verify their developer account and join or create a developer organization. In the paired Meta Horizon mobile app, select the headset, then **Headset Settings → Developer Mode**. Enable it and restart the headset if prompted.
5. **USB.** Connect one unlocked Quest directly to the computer with a USB-C data cable. Put on the headset and approve **Allow USB debugging** only for a trusted computer. File access alone is insufficient. Leave the headset awake at Home with Veloji closed. You can revoke USB debugging access when testing is finished.

## Choose the build

### Editable Blender project

Open the saved map in **Object Mode**. If the last build succeeded and the map is unchanged, proceed to [Run the test](#run-the-test). After editing the map or any linked assets, follow the [build instructions](veloji_maps/guide.md#order).

In Blender Python, require `v.validate()["accepted"]` before building. For a project with scenery, call `v.build_project(absolute_blend)` with the full path of the open project. For a route-only project, save with `v.save("Save route before testing")`, then call `v.build_start()`. Both build calls return a job ID in `job`. Poll `v.build_status(job)` until `ok` is true and `state` is `done`. Stop on an error and follow the returned `fix`.

### Existing map package

Use this option to test a delivered version with its original scenery. Start in a new, unsaved, empty scene and call `v.open_quest_build(pack_folder, project_path)` in Blender Python.

- `pack_folder` is the absolute local path to the folder containing `manifest.json` and `blobs/`.
- `project_path` is a new absolute `.blend` filename in an existing folder outside the package. Choose a name with no existing sibling `.veloji` folder.

Check `readOnly`, `mapId`, `revision` and `manifestSha256` against the intended release. Blender displays the route. Quest loads the full verified package, including the original scenery. Keep the new `.blend` and its sibling `.veloji` folder together. **Do not edit, resave or rebuild this test copy.** To make changes, return to the editable source project.

## Run the test

Choose one button in the **Veloji** sidebar. Before choosing **Benchmark**, remove the headset, then confirm **Start Benchmark**. Keep Blender open and watch the sidebar for progress and results. Run one test at a time. Quit Veloji on Quest and return to Home before the next test.

### For AI agents

Confirm the intended map, test mode and permission to use USB, copy the build and launch Veloji if the owner has not already specified them. Ask the owner to quit any running game themselves. Never interrupt a session, change headset sensors or request credentials, codes, device IDs or screenshots.

Run these calls one at a time inside the intended Blender process. Check `ok` after each call.

```python
import veloji_maps as v
v.hello()
v.status()
v.guide("quest-setup")
v.quest_status()
```

Check the process, open file, add-on version and unsaved changes. Only `v.quest_status()` in this sequence contacts the headset. It checks USB readiness without starting the game. Require `ok` and the requested capability, `preview` or `benchmark`. If a step is missing, explain it to the owner and retry the check after they complete it.

Use the Python call from the table above in place of pressing the button. Before calling `v.benchmark()`, confirm that the owner has removed the headset and can keep it awake. The Python call starts the job directly.

Poll `v.quest_job()` in the same Blender process while `state` is `running`. The current step is in `progress.phase`. A successful start only confirms that Blender accepted the job.

| Test | Result required for success |
| --- | --- |
| Preview | `ok` is true, `state` is `done` and `status` is `loaded` |
| Benchmark | `ok` is true, `state` is `done`, `status` is `complete` and `metrics` is present |

Report the returned `error` and `fix` on failure. For a delivered version, compare the result's `manifestSha256` with the value returned by `v.open_quest_build()`.

## Troubleshooting

| Response | What to do |
| --- | --- |
| `adb_missing` | Check for an existing ADB installation. If needed, extract the full [Google SDK Platform-Tools](https://developer.android.com/tools/releases/platform-tools) archive in a trusted tools directory, add the `platform-tools` folder to `PATH` and restart Blender. Keep executables outside map folders. |
| `quest_not_connected` or `quest_usb_required` | Unlock the headset. Check Developer Mode, the USB port and the data cable. |
| `quest_not_authorized` | Approve USB debugging inside the headset. Reconnect the cable if the prompt is missing. |
| `quest_multiple_devices` | Disconnect other ADB devices and wireless debugging sessions. Leave one Quest connected by USB. |
| `quest_not_home`, `quest_not_ready` or `veloji_running` | Quit Veloji and leave the unlocked headset awake at Quest Home. |
| `veloji_missing`, `quest_update_required` or `quest_mode_unavailable` | Check for a compatible Store release. Open it once after updating, then quit. |
| `build_not_current` or `quest_invalid_build` | Save and rebuild an editable project. For an archived release, verify the original package and open a fresh test copy under a new name. |
| `quest_busy` | Wait for the active job to finish before starting another test. |

## Check surface detail

Use **2K by default** for prominent slopes, terrain and road surfaces when the source has enough
detail and the texture budget allows it. Fit the long edge to 2048 pixels, preserve proportions
and never upscale. Choose 1K or less for secondary assets. Use 4K only for exceptional detail
with room in the budget. The [surface guide](README.md#choose-texture-resolution) covers distant
terrain, procedural walls, grass and sky.

A resolution comparison is optional. When diagnosing a problem, change only resolution. Keep
headset, app version, route, geometry, lighting and warm-up fixed. Repeat each run and report the
spread of results. Remove the headset before starting **Benchmark**.

At 72 Hz the frame budget is 13.89 ms. Compare average FPS, frame time at the 99th percentile, GPU time at the 95th percentile, frames longer than 20.83 ms, dropped frames and sampled peak memory. Use `metrics.stretches` to identify the slowest section. Missing or null values mean the measurement was unavailable. Some Meta runtimes also report zero when the dropped-frame counter is unavailable.

The benchmark samples four sections of a solo ride at 200 W. Performance elsewhere on the route or in a group can differ. Keep the higher resolution when it visibly improves the scene and repeated runs leave enough frame time and memory at the target refresh rate.
