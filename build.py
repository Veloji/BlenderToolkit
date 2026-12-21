"""Build the Blender 5.3 Windows extension offline with Python 3.13."""
import hashlib
import json
from pathlib import Path
import sys
import zipfile

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "veloji_maps"


def checked(data, pin):
    if len(data) != pin["bytes"] or hashlib.sha256(data).hexdigest() != pin["sha256"]:
        raise ValueError("Encoder input does not match the release pin")
    return data


def main():
    if len(sys.argv) != 2:
        raise SystemExit("Pass the official Windows astcenc ZIP path")
    import io
    pins = json.loads((SRC / "vendor/velojimaps_visual/bin/ASTCENC.json").read_bytes())
    spec = pins["binaries"]["windows-x64"]
    archive = checked(Path(sys.argv[1]).read_bytes(), pins["zips"][spec["zip"]])
    with zipfile.ZipFile(io.BytesIO(archive)) as original:
        binary = checked(original.read(spec["member"]), spec)
    files = {"bin/windows-x64/" + spec["file"]: binary}
    for path in SRC.rglob("*"):
        if path.is_symlink() or path.is_junction():
            raise ValueError("Use a checkout without links")
        if path.is_file() and path.suffix in {".md", ".py", ".txt", ".json", ".toml"}:
            files[path.relative_to(SRC).as_posix()] = path.read_bytes()
    target = ROOT / "veloji_maps-0.6.1-windows-x64.zip"
    with zipfile.ZipFile(target, "x") as out:
        for name, data in sorted(files.items()):
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            out.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    print(target.name, hashlib.sha256(target.read_bytes()).hexdigest())


if __name__ == "__main__":
    main()

