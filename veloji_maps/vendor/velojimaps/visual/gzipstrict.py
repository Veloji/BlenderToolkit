"""Every visual file's caps and codec, read strictly (FV/VISUAL.md sections 1.2 and 1.3); the readers' refusal.

decode(stored, codec, raw_size) gives a file's raw bytes or refuses with the code of section 9. The gzip profile is
checked in section 1.3's order: the ID bytes and CM (gzip_header), FLG 0 (gzip_flags), MTIME 0 and OS 255
(gzip_header), a deflate stream that inflates (gzip_data) to exactly rawSize bytes within the stored bytes
(gzip_size), exactly the 8-byte trailer after it (gzip_trailing), its CRC32 (gzip_crc) and ISIZE (gzip_size). XFL is
free. Standard library only; it also runs on Python 3.12 (the game's CI runs the pinned copy there).
"""

import json
import struct
import zlib
from pathlib import Path

from velojimaps import limits, safefs

STORED_MAX = limits.VISUAL_FILE_STORED_MAX
RAW_MAX = limits.VISUAL_FILE_RAW_MAX
CODECS = ("none", "gzip")
LIMITS_FILE = Path(__file__).resolve().parent.parent.parent / "spec" / "visual_limits.json"
CATALOGUE_FILE = LIMITS_FILE.parent / "materials.catalogue.json"
_SPEC_MAX = 1024 * 1024


class Refused(Exception):
    """A visual file or index refused with its code (FV/VISUAL.md section 9)."""

    def __init__(self, code, detail=""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def _spec(path):
    return json.loads(safefs.read_bounded(path, _SPEC_MAX).decode("ascii"))


def load_limits(path=LIMITS_FILE):
    """The numbers of spec/visual_limits.json (the app's limits, the scale cap, the resident-splat rule)."""
    return _spec(path)["limits"]


def load_catalogue(path=CATALOGUE_FILE):
    """The material catalogue of spec/materials.catalogue.json, by key."""
    return {m["key"]: m for m in _spec(path)["materials"]}


def check_caps(size, raw_size):
    """stored_too_large and raw_too_large, before anything is allocated for the file."""
    if size > STORED_MAX:
        raise Refused("stored_too_large", f"{size} bytes stored, over {STORED_MAX}")
    if raw_size > RAW_MAX:
        raise Refused("raw_too_large", f"{raw_size} bytes raw, over {RAW_MAX}")


def decode(stored, codec, raw_size):
    """The raw bytes of one visual file of codec "none" or "gzip" whose entry lists raw_size."""
    stored = bytes(stored)
    check_caps(len(stored), raw_size)
    if codec == "none":
        if len(stored) != raw_size:
            raise Refused("index_files", "codec none: size and rawSize differ")
        return stored
    if codec != "gzip":
        raise Refused("blob_format", f"codec {codec!r}")
    if len(stored) < 18 or stored[:3] != b"\x1f\x8b\x08":
        raise Refused("gzip_header", "not a gzip member of the profile")
    if stored[3] != 0:
        raise Refused("gzip_flags", "FLG is not 0")
    if stored[4:8] != b"\x00\x00\x00\x00" or stored[9] != 0xFF:
        raise Refused("gzip_header", "MTIME is not 0 or OS is not 255")
    inflater = zlib.decompressobj(-15)
    try:
        raw = inflater.decompress(stored[10:], raw_size + 1)
    except zlib.error as error:
        raise Refused("gzip_data", str(error)) from None
    if len(raw) != raw_size or not inflater.eof:
        raise Refused("gzip_size", "the deflate stream does not give exactly rawSize bytes within the file")
    tail = inflater.unused_data
    if len(tail) != 8:
        raise Refused("gzip_trailing", f"{len(tail)} bytes after the deflate stream, not the 8-byte trailer")
    crc, isize = struct.unpack("<II", tail)
    if crc != zlib.crc32(raw):
        raise Refused("gzip_crc", "CRC32")
    if isize != raw_size:
        raise Refused("gzip_size", "ISIZE is not rawSize")
    return raw
