"""The gzip profile of every visual file and the writers' 3 % rule (FV/VISUAL.md section 1.3).

Every gzip member goes through the reference writer's one helper, velojimaps.gzipfixed (level 6, one member, MTIME 0,
OS 255, no name), never gzip.compress, whose header differs between Python versions. A file keeps gzip only where it
saves at least 3 %: 100 x size <= 97 x rawSize, in integers; else it is stored as it is, codec "none".
"""

from velojimaps import gzipfixed


def keeps_gzip(size, raw_size):
    """True when a gzip member of `size` bytes saves at least 3 % of `raw_size`."""
    return 100 * size <= 97 * raw_size


def stored(raw):
    """(codec, stored bytes) of one visual file's raw bytes."""
    if not isinstance(raw, (bytes, bytearray, memoryview)):
        raise TypeError("gz.stored takes bytes")
    raw = bytes(raw)
    member = gzipfixed.compress(raw)
    if keeps_gzip(len(member), len(raw)):
        return "gzip", member
    return "none", raw
