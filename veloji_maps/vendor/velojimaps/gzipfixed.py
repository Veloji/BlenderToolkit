"""The gzip profile of every visual file (FV/VISUAL.md section 1): the one helper every Python writer uses.

One member: the header 1f 8b 08 00 00 00 00 00 00 ff (CM 8, FLG 0, MTIME 0, XFL 0, OS 255: no name, no extra, no
comment, no header CRC), a raw deflate stream at level 6, then CRC32 and ISIZE, and no byte after the member. The level
is part of the bytes, so it is fixed.

Never gzip.compress: with mtime=0, Python 3.11 and 3.12 keep zlib's own header, whose OS byte is the platform's, while
3.13 writes 255. On 3.13 the two give the same bytes (tests/test_gzipfixed.py).
"""

import struct
import zlib

LEVEL = 6

# ID1, ID2, CM (deflate), FLG, MTIME (4 bytes), XFL (0: zlib's mark for levels 2 to 8), OS (255: unknown)
HEADER = struct.pack("<BBBBLBB", 0x1F, 0x8B, 8, 0, 0, 0, 255)


def compress(raw):
    """The stored bytes of one gzip member holding raw, written by the profile."""
    if not isinstance(raw, (bytes, bytearray, memoryview)):
        raise TypeError("gzipfixed.compress takes bytes")
    raw = bytes(raw)
    return HEADER + zlib.compress(raw, LEVEL, wbits=-15) + struct.pack("<LL", zlib.crc32(raw), len(raw))
