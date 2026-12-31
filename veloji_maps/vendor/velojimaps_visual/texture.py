"""The texture writer: RGBA8 images or ready ASTC blocks to ktx2astc@1 files (FV/VISUAL.md section 4).

- mip_chain: the full chain of KTX 2.0's sizes (level i is max(1, w >> i) by max(1, h >> i)); each level from the one
  above by a 2 x 2 box on 8-bit values, (a + b + c + d + 2) // 4 (rounded half up, integers only); a side of 1 repeats
  its one row or column; an odd side over 1 leaves its last row or column out (KTX 2.0's sizes; question Q5).
- encode_astc: one level through the pinned astcenc (velojimaps_visual/bin/ASTCENC.json: per platform one binary and
  its SHA-256, checked before every run), with a fixed argument list: -cl (UNORM) or -cs (SRGB), the block, -medium;
  the 16-byte .astc header is checked and dropped. Its input is a plain RGBA8 PNG of the level, deflated at zlib level 1
  (ruling E12 (3)): it is never delivered, and astcenc reads the same pixels at any level.
- ktx2: the KTX 2.0 container of ready ASTC levels (level 0 first in the list): the 80-byte header, the level index,
  the Khronos basic data format descriptor of the vkFormat, no key/value data, the levels smallest first, each at the
  next multiple of 16, level 0 ending the file. It also takes ready blocks (void-extent tiles of made-up scenery).
- check_size, texture_file_from_blocks, texture_file: the refusals (texture_too_large: a side over 8,192 or over the
  slot's maxSize, a file over 32 MiB raw or 16 MiB stored).
"""

import hashlib
import json
import os
import platform as _platform
import struct
import subprocess
import sys
import tempfile
import zlib

import numpy as np

from velojimaps import limits
from velojimaps_visual import VisualError, gz

KTX2_ID = bytes([0xAB, 0x4B, 0x54, 0x58, 0x20, 0x32, 0x30, 0xBB, 0x0D, 0x0A, 0x1A, 0x0A])
VK = {(4, False): 157, (4, True): 158, (6, False): 165, (6, True): 166, (8, False): 171, (8, True): 172}
SIDE_MAX = limits.TEXTURE_SIDE_MAX
RAW_MAX = limits.VISUAL_FILE_RAW_MAX
STORED_MAX = limits.VISUAL_FILE_STORED_MAX
HEADER_BYTES = 80
PIN_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bin", "ASTCENC.json")
TOOLS_VARIABLE = "VELOJI_ASTCENC_DIR"
ASTC_MAGIC = 0x5CA1AB13


def vk_format(block, srgb):
    """Vulkan's VK_FORMAT_ASTC_<b>x<b>_UNORM/SRGB_BLOCK number."""
    try:
        return VK[(block, bool(srgb))]
    except KeyError:
        raise ValueError(f"no ASTC {block}x{block} format") from None


def level_sizes(width, height):
    """(width, height) of every level of the full chain, level 0 first."""
    sizes = [(width, height)]
    while sizes[-1] != (1, 1):
        w, h = sizes[-1]
        sizes.append((max(1, w >> 1), max(1, h >> 1)))
    return sizes


def astc_length(width, height, block):
    """The bytes of one ASTC level: ceil(w / b) x ceil(h / b) blocks of 16 bytes."""
    return -(-width // block) * -(-height // block) * 16


# --- mips ---

def _half(a):
    """The next level of one RGBA8 level (h, w, 4)."""
    h, w = a.shape[:2]
    a = a.astype(np.uint16)
    rows = a[0:2 * (h // 2):2] + a[1:2 * (h // 2):2] if h > 1 else a * 2
    cols = rows[:, 0:2 * (w // 2):2] + rows[:, 1:2 * (w // 2):2] if w > 1 else rows * 2
    return ((cols + 2) // 4).astype(np.uint8)


def mip_chain(rgba):
    """Every level of an RGBA8 image (height, width, 4), level 0 first."""
    a = np.asarray(rgba)
    if a.dtype != np.uint8 or a.ndim != 3 or a.shape[2] != 4:
        raise ValueError("an RGBA8 array (height, width, 4) of uint8")
    levels = [np.ascontiguousarray(a)]
    while levels[-1].shape[:2] != (1, 1):
        levels.append(_half(levels[-1]))
    return levels


def level_within(rgba, side):
    """The first level of an RGBA8 image with no side over `side`."""
    while max(rgba.shape[:2]) > side:
        rgba = _half(rgba)
    return np.ascontiguousarray(rgba)


# --- void-extent blocks ---

def void_extent_block(rgba8):
    """One ASTC block of one colour (an LDR void-extent block with no extent): the colour as UNORM16, c x 257."""
    r, g, b, a = (int(v) for v in rgba8)
    return struct.pack("<Q4H", 0xFFFFFFFFFFFFFDFC, r * 257, g * 257, b * 257, a * 257)


def solid_levels(width, height, block, rgba8, mips=True):
    """Ready ASTC levels of one colour: every block a void-extent block (no encoder needed)."""
    one = void_extent_block(rgba8)
    sizes = level_sizes(width, height) if mips else [(width, height)]
    return [one * (astc_length(w, h, block) // 16) for w, h in sizes]


# --- the container ---

def descriptor(block, srgb):
    """The Khronos basic data format descriptor of an ASTC vkFormat (44 bytes with its total size)."""
    basic = struct.pack("<IHH", 0, 2, 40) + bytes([162, 1, 2 if srgb else 1, 0])        # ASTC, BT.709, transfer
    basic += bytes([block - 1, block - 1, 0, 0]) + bytes([16, 0, 0, 0, 0, 0, 0, 0])
    sample = struct.pack("<HBB", 0, 127, 0) + bytes(4) + struct.pack("<II", 0, 0xFFFFFFFF)
    body = basic + sample
    return struct.pack("<I", 4 + len(body)) + body


def ktx2(levels, width, height, block, srgb):
    """The raw bytes of a KTX 2.0 file of ready ASTC levels (one level, or the full chain; level 0 first)."""
    vk = vk_format(block, srgb)
    if not (1 <= width <= SIDE_MAX and 1 <= height <= SIDE_MAX):
        raise ValueError("a side from 1 to 8,192")
    full = level_sizes(width, height)
    if len(levels) not in (1, len(full)):
        raise ValueError("one level or the full chain")
    for (w, h), data in zip(full, levels):
        if len(data) != astc_length(w, h, block):
            raise ValueError(f"a {w} x {h} level of {block}x{block} blocks is {astc_length(w, h, block)} bytes")
    count = len(levels)
    dfd = descriptor(block, srgb)
    dfd_offset = HEADER_BYTES + 24 * count
    position = dfd_offset + len(dfd)
    offsets = [0] * count
    body = bytearray()
    for i in range(count - 1, -1, -1):                      # smallest first
        aligned = (position + 15) // 16 * 16
        body += bytes(aligned - position)
        offsets[i] = aligned
        body += levels[i]
        position = aligned + len(levels[i])
    head = KTX2_ID + struct.pack("<9I", vk, 1, width, height, 0, 0, 1, count, 0)
    head += struct.pack("<4I", dfd_offset, len(dfd), 0, 0) + struct.pack("<2Q", 0, 0)
    index = b"".join(struct.pack("<3Q", offsets[i], len(levels[i]), len(levels[i])) for i in range(count))
    return head + index + dfd + bytes(body)


# --- refusals ---

def check_size(width, height, block, mips, max_size=None):
    """texture_too_large for a side over 8,192 or over the slot's maxSize, or a file that would pass 32 MiB raw."""
    if not (1 <= width <= SIDE_MAX and 1 <= height <= SIDE_MAX):
        raise VisualError("texture_too_large", f"{width} x {height}: a side is at most 8,192")
    if max_size is not None and max(width, height) > max_size:
        raise VisualError("texture_too_large", f"{width} x {height}: the slot takes at most {max_size}")
    sizes = level_sizes(width, height) if mips else [(width, height)]
    raw = HEADER_BYTES + 24 * len(sizes) + 44 + sum(astc_length(w, h, block) + 15 for w, h in sizes)
    if raw - 15 * len(sizes) > RAW_MAX:
        raise VisualError("texture_too_large", f"{width} x {height} at {block}x{block}: over 32 MiB; use 8x8 or a "
                          "smaller image")


def texture_file_from_blocks(levels, width, height, block, srgb, max_size=None):
    """The raw bytes of one ktx2astc@1 file of ready levels, after the writer's refusals."""
    check_size(width, height, block, len(levels) > 1, max_size)
    raw = ktx2(levels, width, height, block, srgb)
    if len(raw) > RAW_MAX:
        raise VisualError("texture_too_large", "over 32 MiB raw")
    codec, stored = gz.stored(raw)
    if len(stored) > STORED_MAX:
        raise VisualError("texture_too_large", f"{len(stored)} bytes stored ({codec}), over 16 MiB: use 8x8 or a "
                          "smaller image")
    return raw


# --- the encoder ---

def platform_word():
    """The platform folder of the pinned binary: windows-x64, linux-x64, macos-arm64 or macos-x64."""
    machine = _platform.machine().lower()
    arch = "arm64" if machine in ("arm64", "aarch64") else "x64"
    system = "windows" if sys.platform.startswith("win") else "macos" if sys.platform == "darwin" else "linux"
    return f"{system}-{arch}"


def pinned_binary(pin=PIN_FILE, tools=None):
    """The path of the pinned astcenc for this platform, after its SHA-256 is checked (texture_encoder_missing)."""
    if tools is None:
        vendor = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        bundled = os.path.join(os.path.dirname(vendor), "bin")
        if os.path.basename(vendor) == "vendor" and os.path.isdir(bundled):
            tools = bundled
        else:
            tools = os.environ.get(TOOLS_VARIABLE)
    try:
        with open(pin, "rb") as handle:
            entry = json.loads(handle.read(1024 * 1024).decode("ascii"))["binaries"][platform_word()]
    except (OSError, KeyError, ValueError):
        raise VisualError("texture_encoder_missing", f"no astcenc pin for {platform_word()}") from None
    if not tools:
        raise VisualError("texture_encoder_missing", f"{TOOLS_VARIABLE} names no folder")
    path = os.path.join(tools, platform_word(), entry["file"])
    try:
        with open(path, "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest()
    except OSError:
        raise VisualError("texture_encoder_missing", f"{path} is not there") from None
    if digest != entry["sha256"]:
        raise VisualError("texture_encoder_missing", f"{path}: its SHA-256 is not the pinned one")
    return path


PNG_LEVEL = 1


def _png(rgba, level=PNG_LEVEL):
    """A plain RGBA8 PNG of one level (the encoder's input file; never delivered), deflated at zlib `level`."""
    h, w = rgba.shape[:2]
    rows = b"".join(b"\x00" + rgba[y].tobytes() for y in range(h))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, level)) + chunk(b"IEND", b""))


def encode_astc(rgba, block, srgb, threads=None, pin=PIN_FILE, tools=None):
    """The ASTC blocks of one RGBA8 level, from the pinned astcenc at -medium."""
    binary = pinned_binary(pin, tools)
    rgba = np.ascontiguousarray(rgba, dtype=np.uint8)
    h, w = rgba.shape[:2]
    with tempfile.TemporaryDirectory(prefix="veloji_astc_") as folder:
        source = os.path.join(folder, "level.png")
        target = os.path.join(folder, "level.astc")
        with open(source, "wb") as handle:
            handle.write(_png(rgba))
        args = [binary, "-cs" if srgb else "-cl", source, target, f"{block}x{block}", "-medium", "-silent"]
        if threads is not None:
            args += ["-j", str(int(threads))]
        done = subprocess.run(args, capture_output=True, timeout=600)
        if done.returncode != 0 or not os.path.exists(target):
            raise VisualError("texture_encoder_missing", f"astcenc failed ({done.returncode})")
        with open(target, "rb") as handle:
            data = handle.read()
    magic, bx, by, bz = struct.unpack_from("<IBBB", data, 0)
    xs = int.from_bytes(data[7:10], "little")
    ys = int.from_bytes(data[10:13], "little")
    if (magic, bx, by, bz, xs, ys) != (ASTC_MAGIC, block, block, 1, w, h) or len(data) != 16 + astc_length(w, h, block):
        raise VisualError("texture_encoder_missing", "astcenc wrote an unexpected file")
    return data[16:]


def _encode_levels(levels, block, srgb, threads, pin, tools):
    """Pack the small mip levels into one ASTC image, in block order.

    The encoder clamps pixels at an image edge. Repeat that edge within each
    partial block so no block sees pixels from two levels.
    """
    first = next((i for i, level in enumerate(levels) if max(level.shape[:2]) <= 512), len(levels))
    if len(levels) - first < 2:
        first = len(levels)
    for level in levels[:first]:
        yield encode_astc(level, block, srgb, threads, pin, tools)
    if first == len(levels):
        return

    tiles = []
    for level in levels[first:]:
        h, w = level.shape[:2]
        padded = np.pad(level, ((0, -h % block), (0, -w % block), (0, 0)), mode="edge")
        rows, cols = padded.shape[0] // block, padded.shape[1] // block
        grid = padded.reshape(rows, block, cols, block, 4)
        tiles.append(grid.transpose(0, 2, 1, 3, 4).reshape(-1, block, block, 4))

    count = sum(len(tile) for tile in tiles)
    cols = min(64, count)
    rows = (count + cols - 1) // cols
    grid = np.zeros((rows * cols, block, block, 4), dtype=np.uint8)
    grid[:count] = np.concatenate(tiles)
    atlas = grid.reshape(rows, cols, block, block, 4).transpose(0, 2, 1, 3, 4)
    payload = encode_astc(atlas.reshape(rows * block, cols * block, 4), block, srgb, threads, pin, tools)
    offset = 0
    for tile in tiles:
        end = offset + len(tile) * 16
        yield payload[offset:end]
        offset = end


def texture_file(rgba, block=6, srgb=False, mips=True, max_size=None, threads=None, pin=PIN_FILE, tools=None):
    """The raw bytes of one ktx2astc@1 file of an RGBA8 image, encoded by the pinned astcenc."""
    a = np.asarray(rgba)
    h, w = a.shape[:2]
    check_size(w, h, block, mips, max_size)
    levels = mip_chain(a) if mips else [a]
    blocks = list(_encode_levels(levels, block, srgb, threads, pin, tools))
    return texture_file_from_blocks(blocks, w, h, block, srgb, max_size)


def authored_file(pixels, colour_space, *, sky=False, block=6, max_size=None, tools=None, pin=PIN_FILE):
    """Encode the linked image for a catalogue slot, or the single-level sRGB sky."""
    if colour_space not in ("srgb", "linear"):
        raise VisualError("texture_colour", "use the colour space of the catalogue slot")
    h, w = pixels.shape[:2]
    try:
        check_size(w, h, block, not sky, max_size)
        return texture_file(pixels, block=block, srgb=sky or colour_space == "srgb", mips=not sky,
                            max_size=max_size, threads=min(4, os.cpu_count() or 1), tools=tools, pin=pin)
    except VisualError as exc:
        if exc.code == "texture_too_large":
            limit = min(max_size, SIDE_MAX) if max_size is not None else SIDE_MAX
            if max(w, h) > limit:
                fix = f"resize the source image to at most {limit} pixels per side and preserve its aspect ratio"
            else:
                fix = ("reduce the source image dimensions, or choose a lighter detail for the picture, to fit the "
                       "32 MiB raw and 16 MiB stored limits")
            raise VisualError(exc.code, fix) from exc
        if exc.code != "texture_encoder_missing":
            raise
        try:
            with open(pin, "rb") as handle:
                version = json.loads(handle.read(1024 * 1024).decode("ascii"))["version"]
        except (OSError, KeyError, ValueError):
            version = "listed in ASTCENC.json"
        raise VisualError(exc.code, f"install the pinned astcenc {version}") from exc


def file_size(raw):
    """(width, height, vkFormat) of one ktx2astc@1 file."""
    vk, _, w, h = struct.unpack_from("<4I", raw, 12)
    return w, h, vk
