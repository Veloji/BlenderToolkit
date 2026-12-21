"""A read-only Quest project binds the visible route to a checked, byte-exact archive."""
from array import array
import hashlib
import json
import os
from pathlib import Path
import tempfile


_MARK = "veloji_quest_archive"
_ARCHIVE = "quest-archive"
_RECEIPT = "quest-archive.json"


def _local(path):
    from velojimaps import safefs
    return (path.is_absolute() and ".." not in path.parts and not path.is_reserved()
            and not any(":" in part for part in path.parts[1:])
            and not str(path).startswith(("\\\\", "//"))
            and not str(path.resolve()).startswith(("\\\\", "//"))
            and not safefs.is_link(path))


def _file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _manifest(folder):
    from velojimaps import limits, safefs
    raw = safefs.read_in_folder(folder, "manifest.json", limits.MANIFEST_MAX_BYTES)
    return hashlib.sha256(raw).hexdigest()


def _scene_hash():
    """Include the editable float curve as well as the INT route and the generated ribbon and markers."""
    import bpy
    from . import scene

    bpy.context.view_layer.update()
    if len(bpy.data.scenes) != 1 or scene.has_visual() or bpy.context.mode != "OBJECT":
        raise ValueError("the archive project has changed")
    route = scene.route_object()
    if route is None or route.name not in bpy.context.scene.objects or len(route.data.curves) != 1:
        raise ValueError("missing route")
    doc = scene.read()
    if doc["VLJ_Map"]["veloji_based_on"]["manifestSha256"] != bpy.context.scene.get(_MARK):
        raise ValueError("the route belongs to another pack")
    h = hashlib.sha256()

    def fields(values):
        h.update(json.dumps(values, sort_keys=True, allow_nan=False, separators=(",", ":")).encode())
        h.update(b"\n")

    def column(rows, field, width, kind):
        values = array(kind, [0]) * (len(rows) * width)
        rows.foreach_get(field, values)
        fields([field, len(values)])
        h.update(values)

    fields(doc)
    for obj in sorted(bpy.context.scene.objects, key=lambda o: o.name):
        if obj.parent or obj.modifiers or obj.constraints or obj.animation_data:
            raise ValueError("the preview is no longer static")
        fields([obj.name, obj.type, [list(row) for row in obj.matrix_world]])
        if obj == route:
            kinds = obj.data.attributes.get("curve_type")
            fields([item.value for item in kinds.data] if kinds else [])
            column(obj.data.attributes["position"].data, "vector", 3, "f")
        elif obj.type == "MESH":
            column(obj.data.vertices, "co", 3, "f")
            column(obj.data.loops, "vertex_index", 1, "i")
            column(obj.data.polygons, "loop_start", 1, "i")
        elif obj.type != "EMPTY":
            raise ValueError("unexpected preview object")
    return h.hexdigest()


def open_build(pack_folder, project_path):
    """Import the checked route for display and keep the original visual files alongside a new .blend."""
    import bpy
    from . import api, creator, quest_build, scene

    if (bpy.data.is_saved or bpy.data.objects or len(bpy.data.scenes) != 1 or scene.has_visual()
            or any(c.name.startswith("VLJ_") for c in bpy.data.collections) or bpy.context.scene.get(_MARK)):
        return creator.fail("scene_not_empty", "Start with a new empty Blender scene.")
    try:
        source, target = Path(pack_folder), Path(project_path)
        if (not _local(target) or target.suffix.lower() != ".blend" or not target.parent.is_dir()
                or not _local(source) or not source.is_dir() or target.resolve().is_relative_to(source.resolve())):
            raise ValueError
        project = target.with_suffix(".veloji")
    except (OSError, ValueError, TypeError, RuntimeError):
        return creator.fail("project_path", "Choose absolute local paths and a new .blend outside the pack.")
    if os.path.lexists(target) or os.path.lexists(project):
        return creator.fail("project_exists", "Choose a new project name. Keep the existing project.")

    try:
        with tempfile.TemporaryDirectory(dir=target.parent, prefix="quest-") as tmp:
            stage = Path(tmp) / _ARCHIVE
            stage.mkdir()
            try:
                digest = _manifest(source)
                quest_build.copy_archive(source, stage, digest)
                if _manifest(stage) != digest:
                    raise ValueError
            except Exception:
                return creator.fail("quest_invalid_build", "Choose a complete, verified local Veloji pack.")
            opened = api.open_route(str(stage))
            if not opened.get("ok"):
                return opened
            bpy.context.scene[_MARK] = digest
            saved = creator.create(str(target))
            if not saved.get("ok", True):
                return saved
            receipt = {"version": 1, "manifestSha256": digest, "sceneSha256": _scene_hash(),
                       "bytes": target.stat().st_size, "blendSha256": _file_hash(target)}
            # create() reserves the new .blend and requires the sibling project directory to be absent.
            project.mkdir()
            stage.rename(project / _ARCHIVE)
            with (project / _RECEIPT).open("x", encoding="utf-8") as file:
                json.dump(receipt, file, sort_keys=True)
            return {"ok": True, "saved": target.name, "readOnly": True, "manifestSha256": digest,
                    "mapId": opened["mapId"], "revision": opened["revision"]}
    except (OSError, RuntimeError, ValueError):
        return creator.fail("quest_archive_save_failed", "Check space and permissions, then use a new project name.")


def unchanged():
    """A changed archive preview never substitutes for the original build. Transport checks every blob again."""
    import bpy
    from velojimaps import hashing, safefs
    try:
        target = Path(bpy.data.filepath)
        marker = bpy.context.scene.get(_MARK)
        if not bpy.data.is_saved or bpy.data.is_dirty or not hashing.is_hex64(marker) or not _local(target):
            return False
        project = target.with_suffix(".veloji")
        archive = project / _ARCHIVE
        if not _local(project) or not _local(archive) or os.path.lexists(project / "last-build.json"):
            return False
        receipt = json.loads(safefs.read_in_folder(project, _RECEIPT, 1024))
        return (receipt["version"] == 1 and marker == receipt["manifestSha256"] == _manifest(archive)
                and target.stat().st_size == receipt["bytes"] and _file_hash(target) == receipt["blendSha256"]
                and _scene_hash() == receipt["sceneSha256"])
    except (OSError, RuntimeError, ValueError, TypeError, LookupError, AttributeError, ReferenceError,
            safefs.UnsafePath, safefs.TooLarge):
        return False
