"""Explicit USB tests of the open saved project. Only a background Blender validates and sends the build."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import time

_last = None
_BUSY = {"ok": False, "error": "quest_busy", "fix": "Wait for the current Quest test to finish."}
_REBUILD = {"ok": False, "error": "build_not_current",
            "fix": "Save this project, run build_start() and wait for build_status(job) to finish."}


def _transport():
    from . import quest
    return quest


@contextmanager
def _exclusive(registry):
    """Keep simultaneous Blender windows on the same profile from competing for the device."""
    with (registry / "quest.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
        else:
            yield True  # Closing the handle also releases the lock on process exit.


def probe():
    """No map is required to diagnose the connection. Never invoked by register, draw or a timer."""
    from . import jobs
    root = jobs.root()
    if not root:
        return dict(jobs.NOT_INSTALLED)
    if jobs.running("quest"):
        return dict(_BUSY)
    with _exclusive(Path(root)) as ready:
        return _transport().probe() if ready else dict(_BUSY)


def current():
    from . import jobs
    if _last is None:
        return {"ok": True, "state": "idle"}
    job, mode = _last
    return dict(jobs.job_status(job), mode=mode)


def _ticket():
    """Pin the exact receipt and saved file when the author clicks. Resolve no caller-supplied path."""
    import bpy
    from velojimaps import pin, safefs

    blend = Path(bpy.data.filepath)
    if not blend.is_absolute() or blend.suffix.lower() != ".blend" or str(blend).startswith(("\\\\", "//")):
        return None
    project = blend.with_suffix(".veloji")
    try:
        if safefs.is_link(project) or safefs.is_link(project / "build"):
            return None
        archive = bpy.context.scene.get("veloji_quest_archive")
        if archive is not None:
            from velojimaps import hashing
            folder = project / "quest-archive"
            if (not isinstance(archive, str) or not hashing.is_hex64(archive) or safefs.is_link(folder)
                    or not folder.is_dir() or (project / "last-build.json").exists()):
                return None
            st = blend.stat()
            return folder, {"archive": archive, "mtime": st.st_mtime_ns, "size": st.st_size}
        raw = safefs.read_in_folder(project, "last-build.json", 1024)
        receipt = json.loads(raw)
        ref = pin.format_map_ref(receipt["mapId"], receipt["revision"])
        folder = project / "build" / ref
        if safefs.is_link(folder) or not folder.is_dir():
            return None
        st = blend.stat()
        return folder, {"receipt": hashlib.sha256(raw).hexdigest(), "mtime": st.st_mtime_ns, "size": st.st_size}
    except (OSError, KeyError, ValueError, TypeError, pin.PinFormatError, safefs.TooLarge, safefs.UnsafePath):
        return None


def _unchanged():
    import bpy
    from . import api, build_state
    try:
        if bpy.context.scene.get("veloji_quest_archive") is not None:
            from . import quest_archive
            return quest_archive.unchanged()
        return build_state.changed(api._doc()) is False
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, IndexError, ReferenceError):
        return False


def start(mode):
    import bpy
    from . import jobs, scene_keys

    global _last
    if mode not in ("preview", "benchmark"):
        return {"ok": False, "error": "quest_mode", "fix": "Use test_on_quest() or benchmark()."}
    if jobs.running("quest"):
        return dict(_BUSY)
    if jobs.running("build"):
        return {"ok": False, "error": "build_busy", "fix": "Wait for build_status(job) to finish."}
    if not scene_keys.has_map():
        return {"ok": False, "error": "no_map", "fix": "Open a saved Veloji map."}
    if not bpy.data.is_saved or bpy.data.is_dirty:
        return {"ok": False, "error": "file_not_saved", "fix": "Save this project and build it before testing."}
    if bpy.context.mode != "OBJECT":
        return {"ok": False, "error": "edit_mode", "fix": "Switch to Object Mode and save the project."}
    ticket = _ticket()
    if not ticket:
        return dict(_REBUILD)
    # Headless scripts can edit the open scene without Blender setting is_dirty.
    # In a window the full comparison runs only in the isolated worker.
    if bpy.app.background and not _unchanged():
        return dict(_REBUILD)
    result = jobs.start_job("quest", {"mode": mode, "ticket": ticket[1]}, saved_file=True)
    if result.get("ok"):
        _last = result["job"], mode
        result.update(mode=mode, fix="poll quest_job()")
    return result


def _run(directory, meta):
    import bpy
    from . import jobs

    def progress(phase):
        jobs.write_json(str(directory / "progress.json"), {"phase": phase, "t": time.time()})

    args = meta["args"]
    mode = args["mode"]
    if mode not in ("preview", "benchmark") or meta["where"]["file"] != bpy.data.filepath:
        return dict(_REBUILD)
    progress("Checking the saved project")
    ticket = _ticket()
    if not ticket or ticket[1] != args["ticket"]:
        return dict(_REBUILD)
    # This can hash millions of vertices and external texture files. Keep it off the UI thread.
    if not _unchanged() or _ticket() != ticket:
        return dict(_REBUILD)
    if (directory / "cancel").exists():
        return {"ok": False, "error": "cancelled", "fix": "Start another test when ready."}
    # The transport verifies the pack itself before any device transfer.
    options = {"archive": ticket[1]["archive"]} if "archive" in ticket[1] else {}
    return _transport().run(ticket[0], mode, progress, registry=directory.parent, **options)


def worker(directory):
    from . import jobs
    try:
        with _exclusive(directory.parent) as ready:
            meta = jobs.read_json(str(directory / "job.json"))
            result = _run(directory, meta) if ready else dict(_BUSY)
    except Exception:  # Never include paths or tool output in an API failure.
        result = {"ok": False, "error": "quest_worker_failed",
                  "fix": "Rebuild the saved project and follow guide('quest-setup')."}
    jobs.write_json(str(directory / "result.json"), result)


if __name__ == "__main__":
    import sys
    # Import from this installed extension. Never resolve a module or program from the .blend folder.
    here = Path(__file__).resolve().parent
    sys.path[:0] = [str(here.parent), str(here / "vendor")]
    from veloji_maps import quest_jobs
    quest_jobs.worker(Path(sys.argv[sys.argv.index("--") + 1]))
