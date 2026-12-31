"""Blank what no triangle shows of a few pictures in one isolated Python process."""
import json
from pathlib import Path
import sys


def run(folder):
    from velojimaps_visual import coverage
    from velojimaps_visual.build import WrittenFile

    def file(row):
        return WrittenFile(row["entry"], Path(row["path"]))

    done = []
    for number, (whole, parts) in enumerate(json.loads((folder / "input.json").read_bytes())):
        whole = file(whole)
        small, share = coverage.shown_file(whole, [(file(part), uv, repeats) for part, uv, repeats in parts])
        if small is not whole:
            (folder / f"{number}.bin").write_bytes(small.stored)
        done.append({"entry": None if small is whole else small.entry, "shown": share})
    (folder / "result.json").write_text(json.dumps(done), encoding="utf-8")


if __name__ == "__main__":
    # Under -I the installed vendor directory (or source checkout) is not on sys.path.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    for path in sys.argv[1:]:
        run(Path(path))
