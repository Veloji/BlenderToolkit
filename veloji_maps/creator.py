"""Local authoring and the handoff from a verified MCP commit. No credentials or network."""
import hashlib
import json
import os
from pathlib import Path


def fail(code, fix):
    return {"ok": False, "error": code, "fix": fix}


def create(path):
    import bpy
    from . import scene, scene_keys
    if not scene_keys.has_map():
        return fail("no_map", "Import a route before saving the project.")
    if bpy.data.is_saved:
        return fail("already_saved", "Check hello() and use save(reason) on the open project.")
    target = Path(path)
    if (not target.is_absolute() or target.suffix.lower() != ".blend" or not target.parent.is_dir()
            or ".." in target.parts or target.is_reserved() or ":" in target.name):
        return fail("project_path", "Choose a new absolute .blend filename in an existing local folder.")
    if os.path.lexists(target) or os.path.lexists(target.with_suffix(".veloji")):
        return fail("project_exists", "Choose a new project name. Keep the existing file and build folder.")
    if not bpy.data.collections.get("VLJ_Scenery"):
        scene.root().children.link(bpy.data.collections.new("VLJ_Scenery"))
    # Reserve the name before invoking Blender's noninteractive Save As.
    try:
        with target.open("xb"):
            pass
    except FileExistsError:
        return fail("project_exists", "Choose another name.")
    backups = bpy.context.preferences.filepaths
    count = backups.save_version
    try:
        backups.save_version = 0
        result = bpy.ops.wm.save_as_mainfile(filepath=str(target), check_existing=False)
        if "FINISHED" not in result or not target.stat().st_size:
            return fail("save_failed", "Check the folder and available space.")
    finally:
        backups.save_version = count
        if target.is_file() and target.stat().st_size == 0:
            target.unlink()
    return {"saved": target.name, "collection": "VLJ_Scenery"}


def project_build(path):
    import bpy
    from . import api, scene, scene_keys
    if not scene_keys.has_map():
        return fail("no_map", "Import a route first.")
    if not scene.has_visual():
        return fail("no_scenery", "Check VLJ_Scenery and VLJ_Splats. Use build_start for a route-only project.")
    if not bpy.data.is_saved:
        result = create(path)
        if not result.get("ok", True):
            return result
    elif (not os.path.isabs(path) or not os.path.isfile(path)
          or not os.path.samefile(path, bpy.data.filepath)):
        return fail("wrong_project", "Compare hello() with the intended .blend before saving.")
    else:
        result = api.save("Save editable scenery before building")
        if not result["ok"] or bpy.data.is_dirty:
            return fail("save_failed", "Save the intended file and retry.")
    validated = api.validate()
    if not validated.get("accepted"):
        return dict(validated, ok=False, error=validated.get("code") or validated.get("error", "validation_failed"))
    return dict(api.build_start(), saved=os.path.basename(bpy.data.filepath))


def record(pack_folder, map_id, revision, manifest_sha256):
    """Match the server read-back to the prepared manifest AND this project's last local build."""
    import bpy
    from . import api, scene, scene_keys
    from velojimaps import draft, safefs
    if not scene_keys.has_map() or not bpy.data.is_saved or bpy.data.is_dirty:
        return fail("project_not_ready", "Use the saved, unmodified project that produced this upload.")
    if not isinstance(map_id, str) or map_id == draft.DRAFT_MAP_ID or type(revision) is not int or revision < 1:
        return fail("invalid_revision", "Use the real map ID and revision returned by MCP.")
    current, next_local, based = api._build_numbers(api._doc())
    import re
    if not re.fullmatch(r"[0-7][0-9a-hjkmnp-tv-z]{25}", map_id):
        return fail("invalid_map", "Use the map ID from MCP.")
    if current and current != map_id:
        return fail("wrong_map", "This Blender project belongs to a different route.")
    if based and revision <= based["revision"]:
        return fail("old_revision", "Use the newer revision confirmed by read_draft.")
    def read(folder):
        return safefs.read_in_folder(Path(folder), "manifest.json", 1 << 20)
    raw = read(pack_folder)
    target = json.loads(raw)
    if (not isinstance(manifest_sha256, str) or hashlib.sha256(raw).hexdigest() != api._hex(manifest_sha256)
            or target.get("mapId") != map_id or target.get("revision") != revision):
        return fail("wrong_receipt", "Compare read_draft with the prepared folder and retry.")
    parent, stem = api._blend_paths()
    build = Path(parent) / (stem + ".veloji") / "build" / f"{current or draft.DRAFT_MAP_ID}@{next_local or 1}"
    if not build.is_dir():
        return fail("no_build", "Keep the local build next to the saved .blend.")
    source = json.loads(read(build))
    source.update(mapId=map_id, revision=revision)
    if source != target:
        return fail("different_build", "The route, credits or scenery differ from the last local build.")
    bound = api.set_based_on(pack_folder)
    if not bound["ok"]:
        return bound
    saved = api.save("Link verified private MCP revision")
    if not saved["ok"]:
        return saved
    return {"mapId": map_id, "revision": revision, "saved": saved["saved"]}

