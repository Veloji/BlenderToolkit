"""Private, content-addressed workspace for repeat scenery builds. The caller owns the cache folder."""
from contextlib import contextmanager, ExitStack
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile

import numpy as np

from velojimaps import canonjson, hashing
from velojimaps.visual import gzipstrict
from velojimaps_visual import __version__


def key(kind, fmt, settings, inputs):
    return hashing.sha256_hex(canonjson.dumps({"kind": kind, "format": fmt, "writer": __version__,
                                               "settings": settings, "inputs": inputs}))


def splat_key(ply_hash, part, parts, cap_cm):
    return key("splat", "vspl@1", {"layout": 32, "codec": "none", "scaleCapCm": cap_cm},
               [ply_hash, part, parts])


def _hash_array(digest, name, value):
    a = np.asarray(value)
    a = np.ascontiguousarray(a, dtype=a.dtype.newbyteorder("<"))
    header = canonjson.dumps([name, a.dtype.str, list(a.shape)])
    digest.update(len(header).to_bytes(4, "little"))
    digest.update(header)
    digest.update(memoryview(a).cast("B") if a.size else b"")


def mesh_fingerprint(slot):
    """Fingerprint a mesh slot after evaluation, including every channel consumed by the writer."""
    digest = hashlib.sha256()
    for name in ("positions", "corners", "faceSizes", "materialIndex", "uv0", "uv1", "colours", "normals",
                 "uv2", "tangents", "signs"):
        if name in slot:
            _hash_array(digest, name, slot[name])
    return digest.hexdigest()


def pixel_fingerprint(pixels):
    digest = hashlib.sha256()
    _hash_array(digest, "RGBA8", pixels)
    return digest.hexdigest()


def synced_folder(folder):
    folder = Path(folder).absolute()
    for env in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial", "Dropbox", "GoogleDrive", "iCloudDrive",
                "Box", "MEGA"):
        location = os.environ.get(env)
        if location and folder.is_relative_to(Path(location).absolute()):
            return True
    names = {p.casefold() for p in folder.parts}
    return bool(names & {"onedrive", "icloud drive", "iclouddrive", "google drive", "my drive", "dropbox",
                         "box", "mega", "mobile documents"}) or any(n.startswith("onedrive - ") for n in names)


def _local(path):
    if path.is_symlink() or path.is_junction():
        raise ValueError(f"cache path is a link: {path.name}")
    return path


@contextmanager
def _exclusive(folder):
    """OS releases this lock if Blender exits during a build. Readers and explicit cleanup use the same lock."""
    with _local(folder / ".lock").open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _replace(source, dest):
    _local(dest)
    try:
        os.replace(source, dest)
    except PermissionError:
        if os.name != "nt" or not dest.is_file():
            raise
        mode = dest.stat().st_mode
        dest.chmod(mode | stat.S_IWRITE)
        try:
            os.replace(source, dest)
        except OSError:
            dest.chmod(mode)
            raise


@contextmanager
def _temporary(folder):
    fd, path = tempfile.mkstemp(suffix=".part", dir=folder)
    os.close(fd)
    path = Path(path)
    try:
        yield path
    finally:
        if path.exists():
            if os.name == "nt":
                path.chmod(stat.S_IREAD | stat.S_IWRITE)
            path.unlink()


def _unlink_version_link(path):
    """Unlink one read-only Windows file name, preserving all other hard links."""
    import ctypes
    from ctypes import wintypes

    api = ctypes.WinDLL("kernel32", use_last_error=True)
    open_file = api.CreateFileW
    open_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                          wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    open_file.restype = wintypes.HANDLE
    set_info = api.SetFileInformationByHandle
    set_info.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    set_info.restype = wintypes.BOOL
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    delete_access, share_all, open_existing, open_reparse_point = 0x10000, 7, 3, 0x00200000
    handle = open_file(str(path), delete_access, share_all, None, open_existing, open_reparse_point, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        # FileDispositionInfoEx, with DELETE, POSIX_SEMANTICS and IGNORE_READONLY_ATTRIBUTE.
        disposition = wintypes.DWORD(0x01 | 0x02 | 0x10)
        if not set_info(handle, 21, ctypes.byref(disposition), ctypes.sizeof(disposition)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        api.CloseHandle(handle)


class BuildCache:
    """One build transaction. Put and lookup record which entries the finished version uses."""
    def __init__(self, folder):
        self.folder = Path(folder)
        self.files = self.folder / "files"
        self.path = self.folder / "cache.json"
        self.used = set()
        self.warnings = []
        if synced_folder(folder):
            self.warnings.append({"code": "cache_in_synced_folder", "severity": "warning",
                                  "fix": "move the .blend out of the synced folder: the cache of a map with visual parts can hold many hundreds of MB"})

    def __enter__(self):
        _local(self.folder.parent)
        _local(self.folder).mkdir(parents=True, exist_ok=True)
        self.used.clear()
        self.stack = ExitStack()
        try:
            self.stack.enter_context(_exclusive(self.folder))
            _local(self.files).mkdir(exist_ok=True)
            self.original = _local(self.path).read_bytes() if self.path.exists() else b""
            self.data = json.loads(self.original) if self.original else {"entries": {}, "stamps": {}, "memo": {}, "versions": []}
            self.memo = self.data["memo"]
            return self
        except BaseException:
            self.stack.close()
            raise

    def __exit__(self, exc, value, tb):
        try:
            if exc is None:
                versions = self.data["versions"]
                version = sorted(self.used)
                if version and (not versions or versions[-1] != version):
                    versions.append(version)
                contents = json.dumps(self.data, sort_keys=True, separators=(",", ":")).encode("utf-8")
                if contents != self.original:
                    with _temporary(self.folder) as temp:
                        temp.write_bytes(contents)
                        _replace(temp, self.path)
        finally:
            self.stack.close()

    def _file(self, digest):
        if not hashing.is_hex64(digest):
            raise ValueError("invalid cache digest")
        return _local(self.files / digest)

    def _valid(self, item):
        digest = item["sha256"]
        path = self._file(digest)
        try:
            info = path.stat()
        except FileNotFoundError:
            return False
        return (stat.S_ISREG(info.st_mode) and not info.st_mode & 0o222 and info.st_size == item["size"]
                and info.st_mtime_ns == self.data["stamps"].get(digest))

    def lookup(self, recipe):
        item = self.data["entries"].get(recipe)
        if item and self._valid(item):
            self.used.add(recipe)
            return item
        return None

    def put(self, recipe, visual):
        digest = hashing.parse_blob_id(visual.sha256)
        item = {name: visual.entry[name] for name in ("size", "rawSize", "format", "codec")}
        item.update(sha256=digest, writer=__version__)
        path = self._file(digest)
        if not self._valid(item):
            with _temporary(self.files) as temp:
                temp.write_bytes(visual.stored)
                if _digest(temp) != digest:
                    raise OSError("cache write failed its SHA-256 check")
                temp.chmod(0o444)
                _replace(temp, path)
            self.data["stamps"][digest] = path.stat().st_mtime_ns
        self.data["entries"][recipe] = item
        self.used.add(recipe)
        return item

    def parts(self, recipes, fmt, generate):
        """Reuse every piece of a split file, or run the format's existing writer once for all missing pieces."""
        from velojimaps_visual import index
        hits = [self.lookup(recipe) for recipe in recipes]
        if hits and all(hits):
            return [self.raw(item) for item in hits]
        raw_files = generate()
        if len(raw_files) != len(recipes):
            raise ValueError("the writer produced a different number of parts from the expected split")
        for recipe, raw, hit in zip(recipes, raw_files, hits):
            if hit is None:
                self.put(recipe, index.visual_file(fmt, raw))
        return raw_files

    def mesh_files(self, slots, settings, generate, *, prepared=False):
        """Mesh pieces depend on the author arrays, on the placement used by the world-grid split and on how fine the
        numbers are written."""
        from velojimaps_visual import index
        group = key("mesh", "vmesh@2", settings, [mesh_fingerprint(s) for s in slots])
        groups = self.data.setdefault("meshGroups", {})
        recipes = groups.get(group)
        items = [self.lookup(k) for k in recipes] if recipes else []
        if not items or not all(items):
            raw_files = generate()
            recipes = [key("mesh", "vmesh@2", {"part": i, "parts": len(raw_files)}, [group])
                       for i in range(len(raw_files))]
            items = [self.put(recipe, index.visual_file("vmesh@2", raw))
                     for recipe, raw in zip(recipes, raw_files)]
            groups[group] = recipes
            if not prepared:
                return raw_files
        if prepared:
            from velojimaps_visual.build import WrittenFile
            return [WrittenFile.cached(self, item) for item in items]
        return [self.raw(item) for item in items]

    def unlink_readonly(self, remove, name, error):
        """Windows shares the read-only attribute between the version and its cache link."""
        path = Path(name)
        if os.name != "nt" or not isinstance(error, PermissionError) or not hashing.is_hex64(path.name):
            raise error
        src = self._file(path.name)
        if not src.is_file() or not _local(path).samefile(src):
            # A discarded version can still link to a cache the author moved.
            # Remove its directory entry without changing the other links' attributes.
            version = path.parents[3]
            if (version.parent != self.folder.parent / "build" or not version.name.startswith(".previous-")
                    or path.relative_to(version).as_posix() != hashing.blob_path(path.name)
                    or path.resolve(strict=True) != path.absolute() or _digest(path) != path.name):
                raise error
            _unlink_version_link(path)
            return
        mode = src.stat().st_mode
        src.chmod(mode | stat.S_IWRITE)
        try:
            remove(path)
        finally:
            src.chmod(mode)

    def raw(self, item):
        return gzipstrict.decode(self._file(item["sha256"]).read_bytes(), item["codec"], item["rawSize"])

    def link(self, item, blobs):
        """Install the stored bytes in a build's blobs/sha256/<prefix>/ folder."""
        digest = item["sha256"]
        src = self._file(digest)
        dest = Path(blobs) / Path(hashing.blob_path(digest)).relative_to("blobs")
        for parent in (Path(blobs), dest.parent.parent, dest.parent):
            _local(parent).mkdir(parents=True, exist_ok=True)
        if _local(dest).is_file() and (src.samefile(dest) or _digest(dest) == digest):
            return dest
        with _temporary(dest.parent) as temp:
            temp.unlink()
            try:
                os.link(src, temp)
            except OSError:
                shutil.copyfile(src, temp)
            _replace(temp, dest)
        return dest


def clean(folder, keep_versions=3):
    """Remove only files recorded in this cache and no longer needed by the requested recent builds."""
    if type(keep_versions) is not int or keep_versions < 0:
        raise ValueError("keep_versions must be a nonnegative integer")
    if not (Path(folder) / "cache.json").is_file():
        return {"removed": 0}
    with BuildCache(folder) as store:
        state = store.data
        versions = state["versions"][-keep_versions:] if keep_versions else []
        keep = {key for version in versions for key in version}
        entries = {key: item for key, item in state["entries"].items() if key in keep}
        live = {item["sha256"] for item in entries.values()}
        removed = 0
        for digest in sorted(state["stamps"].keys() - live):
            path = store._file(digest)
            if path.is_file():
                if os.name == "nt":
                    path.chmod(stat.S_IREAD | stat.S_IWRITE)
                path.unlink()
                removed += 1
            del state["stamps"][digest]
        if "meshGroups" in state:
            state["meshGroups"] = {group: parts for group, parts in state["meshGroups"].items() if all(p in keep for p in parts)}
        state.update(entries=entries, versions=versions)
    return {"removed": removed}
