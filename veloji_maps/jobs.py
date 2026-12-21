"""Jobs (A1-R3, A1-R4): long work runs in a child process; bpy is touched only on the main thread.

start_job(kind, args) returns at once with a job id; job_status(id), job_cancel(id) are short; job_wait(id, max_s) in a
window returns a check_is_finished checker for the Blender MCP (a deferred answer, at most WAIT_CAP_S, S2.2's
measurement); without a window it returns the status at once. A job folder <root>/<id>/ holds job.json, the child's
progress.json (its heartbeat) and result.json, and `cancel` when cancelled; the folders are the registry, so a status
survives a Blender restart. Files are written with os.replace, retried on Windows while a reader has them open (S2.2).

Children: Blender's own python.exe -I (sys.executable) for pure computing, with the add-on's parent folder and
<add-on>/vendor on its command line so that it imports veloji_maps.<module> (R92); a background Blender
(bpy.app.binary_path --background --factory-startup <copy.blend> --python ...) on a save_as_mainfile(copy=True) snapshot
only when the work needs bpy. No child opens a network connection (R116). A result is applied in job_status, on the
main thread, only when the same file and the same scene are open (else file_changed).
"""

import json
import os
import subprocess
import sys
import time
import uuid

WAIT_CAP_S = 22.5                 # half the largest deferred wait the client let through (45 s), S2.2 and S2.7 (b)
STALE_S = 5.0                     # a running job whose heartbeat is older, with no process handle here, is lost
HERE = os.path.dirname(os.path.abspath(__file__))
_PROCS = {}                       # job id -> Popen (jobs this Blender started)
_KINDS = {"shape_gpx": os.path.join(HERE, "workers", "shape_gpx.py"),
          "inspect": os.path.join(HERE, "workers", "inspect_build.py"),
          "quest": os.path.join(HERE, "quest_jobs.py"),
          "build": os.path.join(HERE, "workers", "export_visual.py")}
_APPLY = {}                       # kind -> function(result) -> dict, run on the main thread
_TEST_ROOT = [None]
NOT_INSTALLED = {"ok": False, "error": "the add-on is not installed as an extension", "fix": "install it from the zip"}


def set_root_for_tests(path):
    """Only blender_addon/tests/run_in_blender.py calls this, with a folder under its temporary profile."""
    _TEST_ROOT[0] = path


def add_kind_for_tests(kind, worker):
    _KINDS[kind] = worker


def on_done(kind, apply):
    _APPLY[kind] = apply


def root():
    if (__package__ or "").startswith("bl_ext."):
        import bpy
        return bpy.utils.extension_path_user(__package__, path="jobs", create=True)
    if _TEST_ROOT[0] is not None:
        return _TEST_ROOT[0]
    # A headless Python call can import the installed package by its short name.
    # Resolve the same registry Blender uses when it loads the extension.
    if "bpy" not in sys.modules:
        return None
    import bpy
    for repo in bpy.context.preferences.extensions.repos:
        if os.path.normcase(os.path.abspath(repo.directory)) == os.path.normcase(os.path.dirname(HERE)):
            package = f"bl_ext.{repo.module}.veloji_maps"
            return bpy.utils.extension_path_user(package, path="jobs", create=True)
    return None


def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh)
    for _ in range(100):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.01)
    os.replace(tmp, path)


def read_json(path):
    for _ in range(40):
        try:
            with open(path, encoding="utf-8") as fh:
                return json.load(fh)
        except PermissionError:
            time.sleep(0.005)
        except (OSError, ValueError):
            return None
    return None


def _where():
    """What a result must find again before it is applied: the open file and the scene."""
    import bpy

    from . import scene_keys
    sid = scene_keys.scene_id()
    return {"file": bpy.data.filepath, "sceneId": sid,
            "scenePointer": None if sid else str(bpy.context.scene.as_pointer())}


def child_path():
    """sys.path entries a child needs to import veloji_maps.<module> and the vendored velojimaps (R92)."""
    return [os.path.dirname(HERE), os.path.join(HERE, "vendor")]


def start_job(kind, args, snapshot=False, *, saved_file=False):
    import bpy
    base = root()
    if base is None:
        return dict(NOT_INSTALLED)
    if kind not in _KINDS:
        return {"ok": False, "error": f"unknown job kind {kind}", "fix": "see help()"}
    if saved_file:
        if snapshot:
            raise ValueError("choose one Blender file for the job")
        if not bpy.data.is_saved:
            return {"ok": False, "error": "file_not_saved", "fix": "save the file first"}
        if bpy.data.is_dirty:
            return {"ok": False, "error": "file_not_saved", "fix": "save the file first: call save(reason)"}
    t0 = time.perf_counter()
    job_id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8]
    jdir = os.path.join(base, job_id)
    os.makedirs(jdir)
    meta = {"kind": kind, "args": args, "where": _where(), "started": time.time()}
    if snapshot or saved_file:
        scene_file = bpy.data.filepath
        if snapshot:
            scene_file = os.path.join(jdir, "snapshot.blend")
            bpy.ops.wm.save_as_mainfile(filepath=scene_file, copy=True)
        cmd = [bpy.app.binary_path, "--background", "--factory-startup", "--disable-autoexec"]
        if kind in ("build", "quest"):
            # Blender's parallel tangent reductions can round the same corner differently between exports.
            cmd.extend(["--threads", "1"])
        cmd.extend([scene_file, "--python-exit-code", "1", "--python", _KINDS[kind], "--", jdir, *child_path()])
    else:
        cmd = [sys.executable, "-I", _KINDS[kind], jdir, *child_path()]
    if saved_file:
        # Starting a second Blender can block the author's window on Windows.
        # A small Python child launches it and keeps the registry live across a restart.
        cmd = [sys.executable, "-I", __file__, jdir, *cmd]
    write_json(os.path.join(jdir, "job.json"), meta)
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    with open(os.path.join(jdir, "stdout.txt"), "w") as out:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                creationflags=flags)
    meta["pid"] = proc.pid
    write_json(os.path.join(jdir, "job.json"), meta)
    _PROCS[job_id] = proc
    return {"ok": True, "job": job_id, "state": "running", "startMs": round((time.perf_counter() - t0) * 1000, 1)}


class JobCancelled(Exception):
    """The author cancelled the job whose child processes we own."""


def run_children(script, args_list, workers, *, job_folder):
    """Run pure export work in Blender's Python. Return only after every started child has exited."""
    from collections import deque
    from pathlib import Path

    if type(workers) is not int or workers < 1:
        raise ValueError("workers must be a positive integer")
    directory = Path(job_folder)
    pending = deque(args_list)
    total = len(pending)
    next_heartbeat = 0.0
    active = []
    pids = []
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        while pending or active:
            if (directory / "cancel").exists():
                raise JobCancelled()
            for proc in active.copy():
                code = proc.poll()
                if code is None:
                    continue
                active.remove(proc)
                if code:
                    raise RuntimeError(f"export child exited with code {code}")
            while pending and len(active) < workers:
                cmd = [sys.executable, "-I", script, *pending.popleft()]
                proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, creationflags=flags)
                active.append(proc)
                pids.append(proc.pid)
                write_json(str(directory / "children.json"), pids)
            now = time.monotonic()
            if now >= next_heartbeat or not active:
                write_json(str(directory / "progress.json"),
                           {"phase": "export", "completed": total - len(pending) - len(active),
                            "total": total, "t": time.time()})
                next_heartbeat = now + 0.5
            if active:
                time.sleep(0.025)
    finally:
        for proc in active:
            if proc.poll() is None:
                proc.kill()
        for proc in active:
            proc.wait()


def new_job_id():
    return time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8]


def record_finished(kind, result, job_id=None):
    """A job done in the call itself (a build with only a route, S2.16): status reads it at the first poll."""
    base = root()
    if base is None:
        return dict(NOT_INSTALLED)
    job_id = job_id or new_job_id()
    jdir = os.path.join(base, job_id)
    os.makedirs(jdir)
    write_json(os.path.join(jdir, "job.json"), {"kind": kind, "args": {}, "where": _where(), "started": time.time()})
    write_json(os.path.join(jdir, "result.json"), result)
    return {"ok": True, "job": job_id}


def read_result(job_id):
    st = _state(job_id)
    return (st or {}).get("result") or {}


def _state(job_id):
    base = root()
    if base is None or not isinstance(job_id, str) or os.sep in job_id or "/" in job_id or job_id.startswith("."):
        return None
    jdir = os.path.join(base, job_id)
    meta = read_json(os.path.join(jdir, "job.json"))
    if meta is None:
        return None
    proc = _PROCS.get(job_id)
    # Observe exit before reading the final result. A child can finish between reads.
    active = proc is not None and proc.poll() is None
    res = read_json(os.path.join(jdir, "result.json"))
    prog = read_json(os.path.join(jdir, "progress.json")) or {}
    if res is not None:
        state = "done" if res.get("ok") else ("cancelled" if res.get("error") == "cancelled" else "failed")
    elif active:
        state = "running"
    elif proc is not None:
        state = "failed"
    else:
        pulse = read_json(os.path.join(jdir, "worker.json")) or {}
        last = max(prog.get("t", meta["started"]), pulse.get("t", 0))
        state = "running" if time.time() - last < STALE_S else "lost"
    return {"state": state, "meta": meta, "progress": prog, "result": res, "dir": jdir}


def same_place(where):
    now = _where()
    if now["file"] != where["file"]:
        return False
    if where["sceneId"]:
        return now["sceneId"] == where["sceneId"]
    return now["sceneId"] is None and now["scenePointer"] == where["scenePointer"]


def job_status(job_id):
    st = _state(job_id)
    if st is None:
        return {"ok": False, "error": "unknown_job", "fix": "use the job id start_job or build_start gave"}
    meta, res = st["meta"], st["result"]
    out = {"ok": True, "job": job_id, "kind": meta["kind"], "state": st["state"],
           "elapsedS": round(time.time() - meta["started"], 2),
           "progress": {k: v for k, v in st["progress"].items() if k != "t"}}
    if st["state"] in ("failed", "cancelled", "lost"):
        out.update(ok=False, error=(res or {}).get("error") or st["state"],
                   fix=(res or {}).get("fix") or ("the job was cancelled" if st["state"] == "cancelled" else "start the job again"))
        return out
    if st["state"] != "done":
        return out
    applied_flag = os.path.join(st["dir"], "applied")
    if meta["kind"] in _APPLY and not os.path.exists(applied_flag):
        if not same_place(meta["where"]):
            return {"ok": False, "job": job_id, "state": "done", "error": "file_changed",
                    "fix": "open the file and scene the job started from, or start the job again"}
        applied = _APPLY[meta["kind"]](res)
        open(applied_flag, "w").close()
        out.update(applied)
        return out
    out.update({k: v for k, v in res.items() if k not in ("ok", "files")})
    # A build reports a count. Shaping workers use the same key for private file contents.
    if meta["kind"] == "build" and type(res.get("files")) is int:
        out["files"] = res["files"]
    return out


def job_cancel(job_id):
    st = _state(job_id)
    if st is None:
        return {"ok": False, "error": "unknown_job", "fix": "use the job id start_job or build_start gave"}
    if st["state"] == "running":
        open(os.path.join(st["dir"], "cancel"), "w").close()
    return {"ok": True, "job": job_id, "cancelRequested": st["state"] == "running"}


def job_wait(job_id, max_s=0):
    """In a window, a check_is_finished checker for the Blender MCP; otherwise (or with max_s 0) the status now."""
    import bpy
    max_s = min(float(max_s), WAIT_CAP_S)
    if bpy.app.background or max_s <= 0 or _state(job_id) is None:
        return job_status(job_id)
    t_end = time.time() + max_s

    def check_is_finished():
        st = _state(job_id)
        if st is None or st["state"] != "running" or time.time() >= t_end:
            return job_status(job_id)
        return None
    return check_is_finished


def running(kind=None):
    base = root()
    if base is None or not os.path.isdir(base):
        return 0
    return sum(1 for job_id in list(_PROCS) if (st := _state(job_id)) and st["state"] == "running"
               and (kind is None or st["meta"]["kind"] == kind))


def _launch_blender(folder, command):
    """Run only in the isolated Python child. The parent passes the command directly."""
    result = os.path.join(folder, "result.json")
    if os.path.exists(os.path.join(folder, "cancel")):
        write_json(result, {"ok": False, "error": "cancelled"})
        return 0
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, creationflags=flags) as child:
        while child.poll() is None:
            write_json(os.path.join(folder, "worker.json"), {"pid": child.pid, "t": time.time()})
            try:
                child.wait(timeout=1)
            except subprocess.TimeoutExpired:
                continue
    if not os.path.exists(result):
        write_json(result, {"ok": False, "error": "worker_failed", "fix": "check the saved file and build again"})
    return child.returncode


if __name__ == "__main__":
    raise SystemExit(_launch_blender(sys.argv[1], sys.argv[2:]))
