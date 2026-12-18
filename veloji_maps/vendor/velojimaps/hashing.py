"""Content addressing (DOORS.md D6): a blob's id is "sha256:" + 64 lowercase hex digits over its stored bytes."""

import hashlib
import re

_BLOB_ID = re.compile(r"sha256:([0-9a-f]{64})")
_HEX64 = re.compile(r"[0-9a-f]{64}")


def sha256_hex(data):
    return hashlib.sha256(data).hexdigest()


def blob_id(data):
    return "sha256:" + sha256_hex(data)


def manifest_sha256(manifest_bytes):
    """The pin's manifestSha256: SHA-256 of the manifest's exact bytes as stored (D4)."""
    return "sha256:" + sha256_hex(manifest_bytes)


def parse_blob_id(value):
    """The 64 hex digits of a well-formed blob id, or None. Nothing else from pack data is ever used in a path."""
    if not isinstance(value, str):
        return None
    match = _BLOB_ID.fullmatch(value)
    return match.group(1) if match else None


def is_hex64(value):
    return isinstance(value, str) and _HEX64.fullmatch(value) is not None


def blob_path(hex_digest):
    """Where a blob lives inside a pack folder: blobs/sha256/<2 hex>/<64 hex> (the bucket layout, not a door)."""
    if not is_hex64(hex_digest):
        raise ValueError("not a validated hex digest")
    return f"blobs/sha256/{hex_digest[:2]}/{hex_digest}"
