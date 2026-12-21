# Veloji Blender Toolkit

Create an editable cycling route with 3D scenery in Blender. Add landmarks, adjust the course and timed segments, then build a map that Veloji can check and load. The project stays on your computer.

**[Download Veloji Maps 0.5.0 for Windows x64](https://github.com/Veloji/BlenderToolkit/releases/tag/v0.5.0)** · [Guide for AI assistants](veloji_maps/guide.md) · [Connect to Veloji MCP](https://mcp.veloji.com/docs)

This release targets Blender 5.3 on Windows x64 with SSE4.1. The add-on works offline. A local AI assistant can use it through a Blender bridge or a background Blender process. Use [the Creator Kit](https://mcp.veloji.com/docs/format) directly if you prefer to create a route without Blender.

## Alpha Cutout for foliage

In **Material Properties → Veloji Material**, choose **Alpha Cutout** for leaves, needles and other thin shapes. Give the mesh a first UV map (UV0) and link one sRGB RGBA image at **Photo**. Use a straight-alpha PNG up to 2048 × 2048 pixels. Material Preview shows both sides and hides pixels below 0.30 alpha. Check the Photo field when converting an existing material. Save the linked images with your project.

**Check client compatibility before sharing a map.** Alpha Cutout requires a Veloji client with support for `mat.foliage@1` (target 0.41+). Earlier clients can render the whole polygon as a solid face. Installing the add-on does not update the game.

## Install

Use Python 3.11 or newer. Python 3.13 is the tested Windows version. Open [Veloji's verification page](https://veloji.com/routes#creator-release) on the website. Use its command to fetch the installer from this release and verify its SHA-256 before running it. The installer checks the Creator Kit and optional Blender extension with one public key. Both signatures are Base64 on the website. The GitHub ZIP signature is also available as the same bytes in binary form for manual verification.

Use Python 3.13 and OpenSSL or Git for Windows. Choose one of the following options in a fresh directory. The installer refuses to overwrite a previous installation.

- `python -I -B setup_veloji.py VelojiTools` downloads, verifies and unpacks Creator Kit 1.6.0.
- Add `--scenery` to also download and verify Veloji Maps 0.5.0. In Blender 5.3 choose **Edit → Preferences → Get Extensions → menu → Install from Disk** and select the verified extension ZIP intact.
- For a fresh test instead, use `python -I -B setup_veloji.py VelojiTest --blender "C:/Program Files/Blender Foundation/Blender 5.3/blender.exe"`. This installs the extension in a new local profile. Keep the two printed environment variables active for each Blender invocation. Leave out `--factory-startup` so Blender loads the extension.

GitHub's source archives omit the texture encoder. Use the signed Windows x64 ZIP to install the extension. SHA-256 `6f37e428316c37409d220c0668afe148d6160a35d09c5c85f0fe3dcae68ff573`.

## Make an editable route

Read the [Blender guide](veloji_maps/guide.md) for authoring, checks and recording a verified revision. The [Creator Kit upload guide](https://mcp.veloji.com/docs/format/upload.md) covers transfer through Veloji MCP. Preserve the .blend file and linked assets for edits.

## Build from source

Check out the release tag. The [encoder pin](veloji_maps/vendor/velojimaps_visual/bin/ASTCENC.json) records the source, version and checksums for Arm’s texture encoder. Obtain the original [Windows x64 archive from Arm](https://github.com/ARM-software/astc-encoder/releases/tag/5.7.1) separately. With Python 3.13 run the command below. It checks both the archive and encoder, packages the extension and prints its SHA-256. ZIP compression may differ between Python builds. Only the exact release bytes match the supplied signature.

```sh
python -I -B build.py PATH_TO/astcenc-5.7.1-windows-x64.zip
```

## Licences

The Python extension and its bundled Veloji source are licensed under [GPL-3.0-or-later](LICENSE). The release includes the unmodified Arm ASTC encoder 5.7.1, distributed under [Apache-2.0](veloji_maps/licenses/astcenc.txt). The encoder binary is absent from the source tree.

