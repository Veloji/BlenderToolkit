"""The only module that touches the file system.

Reads are bounded: a caller always says how many bytes it accepts, and a larger file is refused after reading at most
one byte more. Writes go through OutputDir, which accepts only plain relative names (no '..', no drive, no backslash, no
device names, no non-ASCII), refuses to overwrite, refuses to write through a symbolic link, and checks that every
resolved path stays inside the output folder. Files are always written as bytes, never in text mode, so no line ending
or locale encoding is ever applied (FIXTURES.md section 1).
"""

import os
import tempfile
import re
import stat
from pathlib import Path

# One path component: ASCII letters, digits and ._@- only, not '.' or '..', not ending in '.' (Windows drops
# trailing dots, so "a." would be written as "a").
_COMPONENT = re.compile(r"[A-Za-z0-9._@-]{1,128}")
_DEVICE = re.compile(r"(con|prn|aux|nul|com[0-9]|lpt[0-9]|conin\$|conout\$)", re.IGNORECASE)


class UnsafePath(Exception):
    """A path that could leave its folder, name a device, or overwrite something."""


class TooLarge(Exception):
    """A file larger than its caller accepts."""

    def __init__(self, limit, unit="bytes"):
        super().__init__(f"more than {limit} {unit}" if unit != "bytes" else f"larger than {limit} bytes")
        self.limit = limit
        self.unit = unit


def check_component(name):
    if not isinstance(name, str) or not _COMPONENT.fullmatch(name) or name.endswith("."):
        raise UnsafePath("invalid path component")
    if _DEVICE.fullmatch(name.split(".", 1)[0]):
        raise UnsafePath("device name")
    return name


def split_relative(relpath):
    """A relative '/'-separated name split into checked components."""
    if not isinstance(relpath, str) or not relpath or "\\" in relpath or ":" in relpath or "\x00" in relpath:
        raise UnsafePath("invalid relative path")
    parts = relpath.split("/")
    for part in parts:
        check_component(part)
    return parts


def _inside(root_real, path_real):
    try:
        return os.path.commonpath([root_real, path_real]) == root_real
    except ValueError:  # different drives
        return False


def check_output_dir(root, require_empty=False):
    """The checks OutputDir makes of its folder, without creating it (the command line runs them before it compiles,
    tools review T-N8): not a symbolic link or a Windows junction, a folder if it exists, empty when require_empty.
    UnsafePath otherwise."""
    root = Path(root)
    if root.is_symlink() or is_link(root):
        raise UnsafePath("the output folder is a symbolic link")
    if root.exists():
        if not root.is_dir():
            raise UnsafePath("the output path is not a folder")
        if require_empty:
            with os.scandir(root) as entries:
                if any(True for _ in entries):
                    raise UnsafePath("the output folder is not empty")


class OutputDir:
    """A folder this tool writes into. Every written path is checked to stay inside it."""

    def __init__(self, root, require_empty=False):
        root = Path(root)
        check_output_dir(root, require_empty)
        if not root.exists():
            os.makedirs(root)
        self.root = root
        self.root_real = os.path.realpath(root)

    def path_of(self, relpath):
        return self.root.joinpath(*split_relative(relpath))

    def write(self, relpath, data):
        if not isinstance(data, (bytes, bytearray)):
            raise TypeError("OutputDir.write takes bytes")
        parts = split_relative(relpath)
        current = self.root
        for part in parts[:-1]:
            current = current / part
            if current.is_symlink():
                raise UnsafePath("a folder on the path is a symbolic link")
            if current.exists():
                if not current.is_dir():
                    raise UnsafePath("a folder on the path is a file")
            else:
                os.mkdir(current)
            if not _inside(self.root_real, os.path.realpath(current)):
                raise UnsafePath("path leaves the output folder")
        target = current / parts[-1]
        if not _inside(self.root_real, os.path.realpath(target)):
            raise UnsafePath("path leaves the output folder")
        if target.is_symlink() or target.exists():
            raise UnsafePath("refusing to overwrite an existing file")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(target, flags, 0o644)
        with os.fdopen(fd, "wb") as handle:
            handle.write(bytes(data))
        return target


_READ_CHUNK = 1024 * 1024


def read_bounded(path, limit, inside=None):
    """The bytes of a regular file of at most `limit` bytes; TooLarge otherwise (after reading at most limit + 1).
    inside: a folder the file's resolved path must stay in (UnsafePath otherwise), for files of a source snapshot.

    The limit may be far larger than the file (a client blob may be listed at up to 2^53 - 1 bytes): the file's size
    is compared with the limit before any byte is read, and the file is read in chunks of at most 1 MiB, so memory
    follows the file, never the limit (tools review T-M1: read(limit + 1) reserved limit + 1 bytes first)."""
    path = Path(path)
    if inside is not None and not _inside(os.path.realpath(inside), os.path.realpath(path)):
        raise UnsafePath("the file resolves outside its folder")
    info = os.stat(path)
    if not stat.S_ISREG(info.st_mode):
        raise FileNotFoundError("not a regular file")
    chunks = []
    total = 0
    with open(path, "rb") as handle:
        if os.fstat(handle.fileno()).st_size > limit:
            raise TooLarge(limit)
        while total <= limit:
            chunk = handle.read(min(_READ_CHUNK, limit + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
    if total > limit:
        raise TooLarge(limit)
    return b"".join(chunks)


def is_regular_file(path):
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def _is_link(entry):
    """A symbolic link, or on Windows any reparse point (a directory junction is not a symlink to is_symlink)."""
    if entry.is_symlink():
        return True
    is_junction = getattr(entry, "is_junction", None)          # Python 3.12+
    if is_junction is not None and is_junction():
        return True
    try:
        attributes = entry.stat(follow_symlinks=False).st_file_attributes   # Windows only
    except (AttributeError, OSError):
        return False
    return bool(attributes & _REPARSE_POINT)


def holds_only_folder(root, name):
    """Whether `root` is a folder (not a link) whose one entry is the folder `name` (not a link either): the corpus
    folder that holds only released/, which regenerating keeps."""
    root = Path(root)
    if not root.is_dir() or is_link(root):
        return False
    with os.scandir(root) as entries:
        found = [(entry.name, entry.is_dir(follow_symlinks=False) and not _is_link(entry)) for entry in entries]
    return found == [(name, True)]


def is_link(path):
    """Whether `path` itself is a symbolic link or, on Windows, any reparse point (a directory junction included), by
    lstat; False when nothing is there."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & _REPARSE_POINT)


def read_in_folder(root, relpath, limit):
    """read_bounded for a file of a pack folder named by a relative '/'-separated path. The file, and every folder
    between `root` and it, must not be a link (is_link), and the resolved path must stay inside `root`; otherwise
    FileNotFoundError, as for a file that is not there (tools review T-S6: the validator followed a link out of the
    pack). `root` itself may be a link."""
    root = Path(root)
    current = root
    for part in split_relative(relpath):
        current = current / part
        if is_link(current):
            raise FileNotFoundError("a link inside the folder")
    try:
        return read_bounded(current, limit, inside=root)
    except UnsafePath:
        raise FileNotFoundError("the file resolves outside its folder") from None


def list_snapshot(root, max_files, max_depth):
    """The regular files under `root` as sorted '/'-separated relative names, without following symbolic links,
    junctions or other reparse points.

    Names that are not plain ASCII path components are left out: a source can never reference them (sourceFileName
    allows only lowercase ASCII). Raises TooLarge when the folder holds more than max_files entries in total."""
    root = Path(root)
    found = []
    seen = 0
    stack = [(root, ())]
    while stack:
        folder, prefix = stack.pop()
        with os.scandir(folder) as entries:
            for entry in entries:
                seen += 1
                if seen > max_files:
                    raise TooLarge(max_files, "entries")
                if _is_link(entry):
                    continue
                name = entry.name
                try:
                    check_component(name)
                except UnsafePath:
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if len(prefix) + 1 < max_depth:
                        stack.append((Path(entry.path), prefix + (name,)))
                elif entry.is_file(follow_symlinks=False):
                    found.append("/".join(prefix + (name,)))
    return sorted(found)


def list_tree(root, max_files=100_000):
    """Every regular file under `root` (for the corpus walk and comparisons), sorted, '/'-separated."""
    root = Path(root)
    found = []
    stack = [(root, ())]
    while stack:
        folder, prefix = stack.pop()
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    stack.append((Path(entry.path), prefix + (entry.name,)))
                elif entry.is_file(follow_symlinks=False):
                    found.append("/".join(prefix + (entry.name,)))
                    if len(found) > max_files:
                        raise TooLarge(max_files)
    return sorted(found)

def install_folder(root, name, populate, matches):
    """Expose the complete version folder at once. A matching existing version may be reused."""
    root = Path(root)
    check_component(name)
    check_output_dir(root)
    target = root / name
    if not os.path.lexists(target):
        with tempfile.TemporaryDirectory(prefix=".mapc-", dir=root) as scratch:
            prepared = Path(scratch) / "version"
            populate(OutputDir(prepared))
            try:
                os.rename(prepared, target)
            except OSError:
                if not os.path.lexists(target):
                    raise
    if is_link(target) or not target.is_dir() or not matches(target):
        raise UnsafePath("the version folder already exists with other bytes")
    return target


def write_once(root, name, data):
    """An intake record appears complete or is already there with exactly the same bytes."""
    root = Path(root)
    check_component(name)
    check_output_dir(root)
    with tempfile.TemporaryDirectory(prefix=".mapc-", dir=root) as scratch:
        prepared = OutputDir(scratch)
        prepared.write("record", data)
        try:
            os.link(prepared.path_of("record"), root / name)
        except FileExistsError:
            if read_in_folder(root, name, len(data)) != data:
                raise UnsafePath("the intake record already exists with other bytes")


def install_download(root, version_name, populate):
    """Build and verify in a sibling temporary directory before publishing to the requested empty output."""
    root = Path(root)
    check_component(version_name)
    check_output_dir(root, require_empty=True)
    ancestor = root.parent
    while not ancestor.exists() and ancestor != ancestor.parent:
        ancestor = ancestor.parent
    check_output_dir(ancestor)
    with tempfile.TemporaryDirectory(prefix=".mapc-download-", dir=ancestor) as scratch:
        prepared = Path(scratch) / "complete"
        version = OutputDir(prepared / version_name)
        populate(version)
        check_output_dir(root, require_empty=True)
        if root.exists():
            os.rename(version.root, root / version_name)
        else:
            os.makedirs(root.parent, exist_ok=True)
            os.rename(prepared, root)
    return root / version_name
