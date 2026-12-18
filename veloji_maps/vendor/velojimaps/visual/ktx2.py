"""The reference reader of ktx2astc@1, one texture file (FV/VISUAL.md section 4): the checks of section 4.2 in order.

read(raw) takes the raw (decoded) bytes and gives the texture's levels, or refuses with the code of the first failing
check: ktx2_header, ktx2_kind, ktx2_size, ktx2_levels, ktx2_index, ktx2_level, ktx2_level_order. The descriptor's
content and the blocks are not checked (any 16 bytes are an ASTC block). Standard library only.
"""

import struct

from velojimaps import limits
from velojimaps.visual.gzipstrict import Refused

IDENTIFIER = bytes([0xAB, 0x4B, 0x54, 0x58, 0x20, 0x32, 0x30, 0xBB, 0x0D, 0x0A, 0x1A, 0x0A])
BLOCKS = {157: (4, False), 158: (4, True), 165: (6, False), 166: (6, True), 171: (8, False), 172: (8, True)}
SIDE_MAX = limits.TEXTURE_SIDE_MAX
HEADER = 80


class Texture:
    """One ktx2astc@1 file's content: vk_format, width, height, block, srgb, levels (bytes, level 0 first)."""

    __slots__ = ("vk_format", "width", "height", "block", "srgb", "levels")

    def __init__(self, vk_format, width, height, block, srgb, levels):
        self.vk_format = vk_format
        self.width = width
        self.height = height
        self.block = block
        self.srgb = srgb
        self.levels = levels


def level_count(width, height):
    return max(width, height).bit_length()


def astc_length(width, height, block):
    return -(-width // block) * -(-height // block) * 16


def read(raw):
    raw = bytes(raw)
    if len(raw) < HEADER or raw[:12] != IDENTIFIER:
        raise Refused("ktx2_header", "not a KTX 2.0 file")
    vk, type_size, w, h, depth, layers, faces, count, scheme = struct.unpack_from("<9I", raw, 12)
    if vk not in BLOCKS or type_size != 1 or depth != 0 or layers != 0 or faces != 1 or scheme != 0:
        raise Refused("ktx2_kind", f"vkFormat {vk}, a 2D ASTC texture without supercompression only")
    if not (1 <= w <= SIDE_MAX and 1 <= h <= SIDE_MAX):
        raise Refused("ktx2_size", f"{w} x {h}")
    if count not in (1, level_count(w, h)):
        raise Refused("ktx2_levels", f"{count} levels")
    dfd_off, dfd_len, kvd_off, kvd_len = struct.unpack_from("<4I", raw, 48)
    sgd_off, sgd_len = struct.unpack_from("<2Q", raw, 64)
    index_end = HEADER + 24 * count
    data_start = dfd_off + dfd_len + kvd_len
    if (len(raw) < index_end or dfd_off != index_end or not 1 <= dfd_len <= 1024 or kvd_len > 4096
            or (kvd_len == 0 and kvd_off != 0) or (kvd_len and kvd_off != dfd_off + dfd_len)
            or sgd_off or sgd_len or data_start > len(raw)):
        raise Refused("ktx2_index", "the level index, the descriptor or the key/value data")
    block, srgb = BLOCKS[vk]
    entries = [struct.unpack_from("<3Q", raw, HEADER + 24 * i) for i in range(count)]
    for i, (offset, length, full) in enumerate(entries):
        want = astc_length(max(1, w >> i), max(1, h >> i), block)
        if length != want or full != want or offset % 16 or offset < data_start or offset + length > len(raw):
            raise Refused("ktx2_level", f"level {i}")
    position = data_start
    for i in range(count - 1, -1, -1):
        aligned = (position + 15) // 16 * 16
        if entries[i][0] != aligned:
            raise Refused("ktx2_level_order", f"level {i} is not where the layout puts it")
        position = aligned + entries[i][1]
    if position != len(raw):
        raise Refused("ktx2_level_order", "level 0 does not end the file")
    return Texture(vk, w, h, block, srgb, [raw[o:o + n] for o, n, _ in entries])
