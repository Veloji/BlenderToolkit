"""Records of a vrp@1 route profile and the two hashes computed over them (ROUTE_PROFILE.md sections 3.2 and 5).

gameplayHash        = "sha256:" + hex(SHA-256("veloji.gameplay.v1" || 0x00 ||
                        for each record in file order with flags bit 0 = 1: canonical header || payload))
segmentGeometryHash = "sha256:" + hex(SHA-256("veloji.segment.v1" || 0x00 ||
                        ROUTE, POINTS, RIDE_WIDTHS (if present), STEERING in file order: canonical header || payload ||
                        this segment's OBJECT record: canonical header || payload))
canonical header    = u16 type, u16 version, u16 (flags & 1), u16 0, u32 payloadLength, u32 0 (little-endian)
"""

import hashlib
import struct

FRAME = 0x0001
ROUTE = 0x0002
POINTS = 0x0003
RIDE_WIDTHS = 0x0004
STEERING = 0x0005
OBJECT = 0x0010
NAME = 0x0020

RECORD_HEADER = struct.Struct("<HHHHII")   # type, version, flags, reserved, payloadLength, reserved
FILE_HEADER = struct.Struct("<8sHHIIIQ")   # magic, formatMajor, formatMinor, headerSize, recordCount, headerFlags, fileSize
MAGIC = b"\x89VRP\r\n\x1a\n"

GAMEPLAY_TAG = b"veloji.gameplay.v1\x00"
SEGMENT_TAG = b"veloji.segment.v1\x00"


class Record:
    """One record: its header fields, its payload (without padding) and where its header starts in the file."""

    __slots__ = ("type", "version", "flags", "payload", "offset", "reserved16", "reserved32", "padding")

    def __init__(self, type, version, flags, payload, offset=None, reserved16=0, reserved32=0, padding=b""):
        self.type = type
        self.version = version
        self.flags = flags
        self.payload = bytes(payload)
        self.offset = offset
        self.reserved16 = reserved16
        self.reserved32 = reserved32
        self.padding = padding

    @property
    def gameplay(self):
        return bool(self.flags & 1)

    def __repr__(self):
        return f"Record(type=0x{self.type:04x}, version={self.version}, flags={self.flags}, len={len(self.payload)})"


def canonical_header(record):
    return RECORD_HEADER.pack(record.type, record.version, record.flags & 1, 0, len(record.payload), 0)


def gameplay_hash(records):
    digest = hashlib.sha256(GAMEPLAY_TAG)
    for record in records:
        if record.flags & 1:
            digest.update(canonical_header(record))
            digest.update(record.payload)
    return "sha256:" + digest.hexdigest()


def segment_geometry_hash(records, segment):
    digest = hashlib.sha256(SEGMENT_TAG)
    for record in records:
        if record.type in (ROUTE, POINTS, RIDE_WIDTHS, STEERING):
            digest.update(canonical_header(record))
            digest.update(record.payload)
    digest.update(canonical_header(segment))
    digest.update(segment.payload)
    return "sha256:" + digest.hexdigest()


def split_records(data):
    """The records of a well-formed profile, without any check beyond what is needed to walk it. The reader in
    vrp.py does the checked walk; this is for files this package wrote itself and for tests."""
    _, _, _, header_size, count, _, _ = FILE_HEADER.unpack_from(data, 0)
    offset = header_size
    found = []
    for _ in range(count):
        rtype, version, flags, res16, length, res32 = RECORD_HEADER.unpack_from(data, offset)
        start = offset + RECORD_HEADER.size
        end = start + length
        padded = (end + 7) // 8 * 8
        found.append(Record(rtype, version, flags, data[start:end], offset, res16, res32, data[end:padded]))
        offset = padded
    return found
