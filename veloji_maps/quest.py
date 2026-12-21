"""USB-only transport for a single verified Blender build and a single Quest.

This module exposes probe() and run(). No caller supplies a serial, a remote path,
an executable or command words. Do not copy process output or serials into job logs.
"""

import functools
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import time

from . import quest_build, quest_report
from .quest_report import Refused

_PACKAGE = "com.veloji.Veloji"
_ACTIVITY = _PACKAGE + "/com.epicgames.unreal.GameActivity"
_FILES = f"/sdcard/Android/data/{_PACKAGE}/files"
_DROPS = _FILES + "/MapDrops"
_REPORTS = _FILES + "/MapReports"
_HOME = {"com.oculus.vrshell", "com.oculus.systemux", "com.oculus.panelapp.library"}
_MODES = ("preview", "benchmark")
_ID = re.compile(r"[0-9a-f]{12}")
_SHA = re.compile(r"[0-9a-f]{64}")
_REPORT_BYTES = 8192
_USB_FIX = "Connect one unlocked Quest by USB and allow USB debugging on the headset."
_HOME_FIX = "Quit Veloji, unlock the headset and leave it at Quest Home. Then retry."
_BUILD_FIX = "Save this Blender project and build it again before sending it to the Quest."
_STORE_FIX = "Check Store support for Creator mode and open the updated Veloji app once. Quit it and retry."


def _answer(function):
    @functools.wraps(function)
    def call(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except Refused as exc:
            return exc.result
        except Exception:
            return {"ok": False, "error": "quest_unavailable",
                    "fix": "Check the local build, available storage and USB connection, then retry."}
    return call


def _locations():
    if sys.platform == "win32":
        for hub in ("Meta Quest Developer Hub", "Meta VR Developer Hub"):
            yield Path("C:/Program Files") / hub / "resources/bin"
        if os.environ.get("LOCALAPPDATA"):
            yield Path(os.environ["LOCALAPPDATA"]) / "Android/Sdk/platform-tools"
    elif sys.platform == "darwin":
        yield Path.home() / "Library/Android/sdk/platform-tools"
    else:
        yield Path.home() / "Android/Sdk/platform-tools"
    for key in ("ANDROID_SDK_ROOT", "ANDROID_HOME"):
        if os.environ.get(key):
            yield Path(os.environ[key]) / "platform-tools"
    for item in os.environ.get("PATH", "").split(os.pathsep):
        if item:
            yield Path(item.strip('"'))


def _find_adb(project=None):
    from velojimaps import safefs
    exe = "adb.exe" if sys.platform == "win32" else "adb"
    # Never choose a binary supplied alongside the document, even on PATH.
    avoid = {Path.cwd().resolve(), Path(tempfile.gettempdir()).resolve()}
    if project is None:
        # A read-only probe can also run before any file has been opened.
        blend = getattr(getattr(sys.modules.get("bpy"), "data", None), "filepath", "")
        if blend:
            project = Path(blend).with_suffix(".veloji")
    if project is not None:
        project = project.resolve()
        avoid.add(project.parent)
    for folder in _locations():
        if (not folder.is_absolute() or ".." in folder.parts
                or str(folder).startswith(("\\\\", "//"))):
            continue
        path = folder / exe
        try:
            actual = folder.resolve()
            if (actual in avoid or str(actual).startswith(("\\\\", "//"))
                    or project is not None and actual.is_relative_to(project)
                    or not path.is_file() or not os.access(path, os.X_OK) or safefs.is_link(path)):
                continue
            if sys.platform != "win32" and (folder.stat().st_mode | path.stat().st_mode) & 0o002:
                continue
            return str(actual / exe)
        except OSError:
            continue
    raise Refused("adb_missing", "Install Meta Quest Developer Hub or Android SDK Platform-Tools, then retry.")


def _adb(program, *args, timeout=12):
    # Ignore redirections to a remote server and implicit device selectors in the environment.
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("ADB_", "ANDROID_ADB_", "ANDROID_SERIAL"))}
    home = Path(program).parent
    if sys.platform == "win32":
        env["PATH"] = os.pathsep.join((str(home), os.path.join(os.environ["SystemRoot"], "System32")))
    try:
        return subprocess.run([program, *args], shell=False, cwd=home, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
                              env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise Refused("adb_timeout", "Check the USB cable and headset. If Veloji opened, quit it before retrying.") from None
    except OSError:
        raise Refused("adb_unavailable", "Check the installed Android SDK Platform-Tools and USB connection.") from None


def _output(result):
    if result.returncode:
        raise Refused("adb_failed", _USB_FIX)
    return result.stdout.decode("utf-8", "replace").strip()


def _missing(result):
    return result.returncode == 1 and b"No such file or directory" in result.stderr + result.stdout


def _drop(launch):
    if not _ID.fullmatch(launch):
        raise Refused("quest_invalid_id", _BUILD_FIX)
    return f"{_DROPS}/creator-{launch}"


def _batches(paths):
    # Leave room for adb's shell service prefix, even on older platform-tools.
    for i in range(0, len(paths), 16):
        yield paths[i:i + 16]


class _Device:
    def __init__(self, project=None):
        self.adb = _find_adb(project)
        listing = _output(_adb(self.adb, "devices", "-l")).splitlines()
        if not listing or listing[0].strip() != "List of devices attached":
            raise Refused("adb_failed", _USB_FIX)
        rows = [line.split() for line in listing[1:] if line.strip()]
        if not rows:
            raise Refused("quest_not_connected", _USB_FIX)
        if len(rows) != 1:
            raise Refused("quest_multiple_devices", "Disconnect other ADB devices and connect just one Quest by USB.")
        row = rows[0]
        if len(row) < 2 or row[1] != "device":
            raise Refused("quest_not_authorized", _USB_FIX)
        serial = row[0]
        ids = [w[13:] for w in row[2:] if w.startswith("transport_id:")]
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", serial) or len(ids) != 1 or not re.fullmatch(r"[1-9]\d{0,15}", ids[0]):
            raise Refused("quest_usb_required", _USB_FIX)
        # Windows does not always print the usb: field. -d selects a real USB transport.
        usb = _adb(self.adb, "-d", "get-serialno")
        if usb.returncode or _output(usb) != serial:
            raise Refused("quest_usb_required", _USB_FIX)
        self.transport = ids[0]
        self.device_hash = hashlib.sha256(serial.encode("ascii")).hexdigest()
        model = _output(self._shell("getprop", "ro.product.model"))
        if not re.fullmatch(r"(?:(?:Meta|Oculus) )?Quest(?: (?:[0-9]+S?|Pro))?", model, re.I):
            raise Refused("not_a_quest", _USB_FIX)
        installed = self._shell("pm", "path", _PACKAGE)
        if installed.returncode or not _output(installed).startswith("package:"):
            raise Refused("veloji_missing", "Install Veloji from the Quest Store and open it once, then quit.")
        self.ready()
        self.capabilities = quest_report.capabilities(self._read("v1"))

    def _shell(self, *words, timeout=12):
        return _adb(self.adb, "-t", self.transport, "shell", *words, timeout=timeout)

    def ready(self):
        # Only the single foreground and power fields cross USB. No app inventory or logs.
        awake = self._shell("dumpsys", "power", "|", "grep", "-m", "1", "mWakefulness=")
        top = self._shell("dumpsys", "activity", "activities", "|", "grep", "-m", "1", "topResumedActivity=")
        if (awake.returncode or top.returncode or not re.match(r"mWakefulness=Awake\b", _output(awake))):
            raise Refused("quest_not_ready", _HOME_FIX)
        match = re.match(r"topResumedActivity=ActivityRecord\{[0-9a-fA-F]+ u\d+ ([a-zA-Z0-9_.]+)/", _output(top))
        if not match or match[1] not in _HOME:
            raise Refused("quest_not_home", _HOME_FIX)
        running = self._shell("pidof", _PACKAGE)
        if running.returncode == 0:
            raise Refused("veloji_running", _HOME_FIX)
        if running.returncode != 1 or running.stdout.strip() or running.stderr.strip():
            raise Refused("quest_not_ready", _HOME_FIX)

    def _read(self, launch):
        if launch != "v1":
            _drop(launch)
        result = self._shell("head", "-c", str(_REPORT_BYTES + 1), f"{_REPORTS}/creator-{launch}.json")
        if _missing(result):
            return None
        if result.returncode:
            raise Refused("quest_reports_unavailable", _STORE_FIX)
        if len(result.stdout) > _REPORT_BYTES:
            raise Refused("quest_report_invalid", _STORE_FIX)
        return result.stdout

    def _matches(self, launch, inventory):
        root = _drop(launch)
        for group in _batches(list(inventory)):
            paths = [root + "/" + rel for rel in group]
            answer = self._shell("sha256sum", *paths, timeout=60)
            if _missing(answer):
                return False
            lines = _output(answer).splitlines()
            if len(lines) != len(paths):
                return False
            for line, rel, path in zip(lines, group, paths):
                if line.split() != [inventory[rel], path]:
                    return False
        return True

    def transfer(self, launch, stage, inventory, previous, progress):
        root = _drop(launch)
        exists = self._shell("test", "-e", root)
        if (exists.returncode != 1 or exists.stderr or self._read(launch) is not None
                or previous and launch == previous["launchId"]):
            raise Refused("quest_id_conflict", "Retry with a fresh launch ID.")
        if previous:
            prev, old_hash = previous["launchId"], previous["manifestSha256"]
            old = _drop(prev)
            # A receipt is per project and device. An altered or missing manifest
            # never authorizes removal, even when the previous ID is known.
            if self._matches(prev, {"manifest.json": old_hash}):
                if old_hash == inventory["manifest.json"] and self._matches(prev, inventory):
                    progress("Reusing the verified copy on Quest")
                    self.ready()
                    _output(self._shell("mv", "-n", old, root))
                    if not self._matches(launch, {"manifest.json": old_hash}):
                        raise Refused("quest_copy_failed", _USB_FIX)
                    return
                self.ready()
                _output(self._shell("rm", "-r", old, timeout=45))
        progress("Copying the checked build to Quest")
        self.ready()
        _output(self._shell("mkdir", "-p", _DROPS))
        _output(self._shell("mkdir", root))
        try:
            # The app-specific filesystem needs the destination hierarchy before push.
            parents = sorted({root + "/" + name.rsplit("/", 1)[0] for name in inventory if "/" in name})
            for group in _batches(parents):
                _output(self._shell("mkdir", "-p", *group))
            for part in ("blobs", "manifest.json"):
                send = _adb(self.adb, "-t", self.transport, "push", str(stage / part), root + "/", timeout=300)
                if send.returncode:
                    raise Refused("quest_copy_failed", "Check free space, USB and access to Veloji's app folder.")
            progress("Checking the copy on Quest")
            if not self._matches(launch, inventory):
                raise Refused("quest_copy_mismatch", "The copy did not verify. Check Quest storage and retry.")
        except Exception:
            # Only the newly, exclusively created partial copy. No launch has been attempted.
            try:
                self.ready()
                self._shell("rm", "-r", root, timeout=45)
            except Refused:
                pass
            raise

    def start(self, launch, mode, digest, progress):
        token = f"{mode}:{launch}:{digest}"
        progress("Starting Veloji on Quest")
        self.ready()
        result = self._shell("am", "start", "-n", _ACTIVITY, "--es", "velojiCreator", token)
        if (result.returncode or result.stderr.strip() or not result.stdout.startswith(b"Starting: Intent")
                or re.search(rb"(?im)^\s*(?:Error|Warning|Exception)", result.stdout)):
            raise Refused("quest_launch_failed", _STORE_FIX)
        deadline = time.monotonic() + (420 if mode == "benchmark" else 90)
        loaded = False
        while time.monotonic() < deadline:
            data = self._read(launch)
            if data is not None:
                report = quest_report.parse(data, launch, mode, digest)
                if mode == "preview" or report["status"] == "complete":
                    return report
                if not loaded:
                    loaded = True
                    progress("Measuring four stretches on Quest")
            time.sleep(1.0)
        raise Refused("quest_report_timeout", "No final report arrived. Check the headset and Store release, then quit Veloji.")


def _previous(registry, key):
    from velojimaps import safefs
    try:
        row = json.loads(safefs.read_in_folder(registry, key, 512))
        if (set(row) == {"launchId", "manifestSha256"} and _ID.fullmatch(row["launchId"])
                and _SHA.fullmatch(row["manifestSha256"])):
            return row
    except (OSError, ValueError, TypeError, safefs.UnsafePath, safefs.TooLarge):
        pass
    return None


def _remember(registry, key, launch, digest):
    from velojimaps import safefs
    if safefs.is_link(registry / key):
        raise Refused("quest_registry_invalid", "Check write access to the add-on jobs folder.")
    tmp = tempfile.NamedTemporaryFile(dir=registry, delete=False)
    try:
        with tmp:
            tmp.write(json.dumps({"launchId": launch, "manifestSha256": digest}).encode())
        os.replace(tmp.name, registry / key)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


@_answer
def probe():
    """Read-only readiness probe. The public result never includes headset details."""
    return _Device().capabilities


@_answer
def run(pack_dir, mode, progress, *, registry=None, archive=None):
    """Check and start a local build. Registry is the add-on's private jobs root."""
    if type(mode) is not str or mode not in _MODES or not callable(progress):
        raise Refused("invalid_argument", "Choose Preview or Benchmark.")
    from velojimaps import safefs
    if registry is None:
        from . import jobs
        registry = jobs.root()
    if not registry or not Path(registry).is_absolute() or safefs.is_link(registry):
        raise Refused("quest_registry_invalid", "Install the add-on in the Blender extensions profile.")
    registry = Path(registry)
    progress("Checking the saved build and all scenery files")
    with tempfile.TemporaryDirectory(dir=registry, prefix="quest-") as tmp:
        stage = Path(tmp)
        try:
            if archive is None:
                inventory = quest_build.checked_copy(pack_dir, stage)
            else:
                if Path(pack_dir).name != "quest-archive" or Path(pack_dir).parent.suffix != ".veloji":
                    raise ValueError("not a pinned project")
                inventory = quest_build.copy_archive(pack_dir, stage, archive)
        except Exception:
            raise Refused("quest_invalid_build", _BUILD_FIX) from None
        progress("Checking USB and Quest Home")
        project_dir = Path(pack_dir).parent if archive is not None else Path(pack_dir).parent.parent
        device = _Device(project_dir)
        if not device.capabilities[mode]:
            raise Refused("quest_mode_unavailable", _STORE_FIX)
        project = os.path.normcase(os.path.realpath(project_dir))
        key = "quest-" + hashlib.sha256(os.fsencode(project) + b"\0" + device.device_hash.encode()).hexdigest() + ".json"
        previous = _previous(registry, key)
        launch = secrets.token_hex(6)
        digest = inventory["manifest.json"]
        device.transfer(launch, stage, inventory, previous, progress)
        _remember(registry, key, launch, digest)
    return device.start(launch, mode, digest, progress)
