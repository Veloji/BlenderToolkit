"""Read the linked sources in a pure Python child. No thread touches Blender."""
import hashlib
import json
from pathlib import Path


def read(scene, folder):
    from .. import jobs

    paths = {level["path"] for block in scene.blocks for level in block["levels"]}
    paths.update(image["path"] for image in scene.textures.values())
    paths.discard(None)
    if len(paths) < 8:
        return {}
    paths = sorted(paths)
    request = folder / "linked-files.json"
    result = folder / "linked-digests.json"
    jobs.write_json(str(request), [str(path) for path in paths])
    try:
        jobs.run_children(__file__, [(folder,)], 1, job_folder=folder)
        hashes = json.loads(result.read_bytes())
        return {path: digest for path, digest in zip(paths, hashes, strict=True) if digest}
    finally:
        request.unlink(missing_ok=True)
        result.unlink(missing_ok=True)


def _digest(name):
    try:
        if Path(name).is_file():
            with open(name, "rb") as stream:
                return hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError:
        pass
    # Leave an unreadable file to the ordinary source checks for its refusal code.
    return None


if __name__ == "__main__":
    import os
    import sys
    from concurrent.futures import ThreadPoolExecutor

    folder = Path(sys.argv[1])
    names = json.loads((folder / "linked-files.json").read_bytes())
    threads = min(4, int(os.environ.get("VELOJI_EXPORT_WORKERS", "4")))
    with ThreadPoolExecutor(threads) as pool:
        digests = list(pool.map(_digest, names))
    (folder / "linked-digests.json").write_text(json.dumps(digests), encoding="ascii")
