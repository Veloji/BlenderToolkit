# Veloji Blender Toolkit

Create an editable cycling route with 3D scenery in Blender. Add landmarks, adjust the course and timed segments, then build a map that Veloji can check and load. The project stays on your computer.

**[Download Veloji Maps 0.2.0 for Windows x64](https://github.com/Veloji/BlenderToolkit/releases/tag/v0.2.0)** · [Guide for AI assistants](veloji_maps/guide.md) · [Connect to Veloji MCP](https://mcp.veloji.com/docs)

This release targets Blender 5.3 on Windows x64 with SSE4.1. The add-on works offline. A local AI assistant can use it through a Blender bridge or a background Blender process. Use [the Creator Kit](https://mcp.veloji.com/docs/format) directly if you prefer to create a route without Blender.

## Install

1. Download `veloji_maps-0.2.0-windows-x64.zip` and its matching `.zip.sig` from the release. GitHub’s automatically generated source archive has a different layout and omits the texture encoder.
2. Verify the archive before installation. The published SHA-256 is `f85e7adb252af757348c70cfdbe545ceaf43901dca54bd38460d6534acdd9dbd`. The following PowerShell 7 check uses the public signing key from [Veloji](https://veloji.com/routes#creator-release). Run it in the download folder.
3. In Blender, choose **Edit → Preferences → Get Extensions → menu → Install from Disk**. Select the verified extension ZIP and enable **Veloji Maps**. For updates save work first and restart Blender after installing.

```powershell
$ErrorActionPreference = 'Stop'
$file = 'veloji_maps-0.2.0-windows-x64.zip'
if ((Get-FileHash $file).Hash -ne 'f85e7adb252af757348c70cfdbe545ceaf43901dca54bd38460d6534acdd9dbd') { throw 'Unexpected ZIP' }
$html = (Invoke-WebRequest 'https://veloji.com/routes' -MaximumRedirection 0).Content
$key = [Convert]::FromBase64String([regex]::Match($html, 'data-veloji-key="([^"]+)"').Groups[1].Value)
if ([Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($key)) -ne '50cb9419f76c04da467ba4bcbd02d89db37e87d8eba511ef43da2d26e9fabf10') { throw 'Unexpected key' }
$rsa = [Security.Cryptography.RSA]::Create()
try {
    $count = 0
    $rsa.ImportSubjectPublicKeyInfo($key, [ref]$count)
    $archive = [IO.File]::ReadAllBytes((Resolve-Path $file))
    $signature = [IO.File]::ReadAllBytes((Resolve-Path "$file.sig"))
    if (!$rsa.VerifyData($archive, $signature, [Security.Cryptography.HashAlgorithmName]::SHA256, [Security.Cryptography.RSASignaturePadding]::Pkcs1)) { throw 'Invalid signature' }
    'Verified Veloji Maps 0.2.0'
} finally { $rsa.Dispose() }
```

## Work with Claude or Codex

Ask your assistant to read [the add-on guide](veloji_maps/guide.md). Start with a new scene or open the intended saved project. To check the active window in Blender’s Python console, run the following.

```python
import veloji_maps as v
print(v.hello())
print(v.status())
print(v.help())
```

- **First build** — Start with a GPX track or a route-only Creator Kit build. Use `create_project` to save a new .blend. Keep linked textures and point clouds alongside it. Put scenery meshes in `VLJ_Scenery` and assign catalogue materials. Use `build_project` to save, validate and build. Inspect the exported map before uploading.
- **Upload** — Use Veloji MCP to reserve and commit a private draft. Keep your .blend, source assets and .veloji working directory local. Verify the stored manifest and route, then call `record_upload` with the prepared folder and the verified receipt.
- **Edit** — Reopen the .blend, change the scenery, rebuild and reserve another revision under the same map ID. A new draft leaves the current ride unchanged. Review the audience before publishing.

The route pack contains the data needed by the game. Keep backups of your project and linked files to preserve the editable scene.

## Build from source

Check out the release tag. The [encoder pin](veloji_maps/vendor/velojimaps_visual/bin/ASTCENC.json) records the source, version and checksums for Arm’s texture encoder. Obtain the original [Windows x64 archive from Arm](https://github.com/ARM-software/astc-encoder/releases/tag/5.7.1) separately. With Python 3.13 run the command below. It checks both the archive and encoder, packages the extension and prints its SHA-256. ZIP compression may differ between Python builds. Only the exact release bytes match the supplied signature.

```sh
python -I -B build.py PATH_TO/astcenc-5.7.1-windows-x64.zip
```

## Licences

The Python extension and its bundled Veloji source are licensed under [GPL-3.0-or-later](LICENSE). The release includes the unmodified Arm ASTC encoder 5.7.1, distributed under [Apache-2.0](veloji_maps/licenses/astcenc.txt). The encoder binary is absent from the source tree.

