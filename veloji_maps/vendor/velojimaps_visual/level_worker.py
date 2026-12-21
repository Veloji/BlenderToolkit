"""Convert successive authored levels in one isolated Python process."""
import json
from pathlib import Path
import sys


def run(folder):
    from velojimaps_visual import VisualError, blocks, index

    request = json.loads((folder / "input.json").read_bytes())
    try:
        parts = blocks.level_files(request["level"], request["block"], request.get("capCm"))
        entries = []
        for number, raw in enumerate(parts):
            visual = index.visual_file("vspl@1", raw)
            (folder / f"{number}.bin").write_bytes(visual.stored)
            entries.append(visual.entry)
        result = {"entries": entries}
    except VisualError as error:
        result = {"error": error.code, "detail": error.detail}
    (folder / "result.json").write_text(json.dumps(result), encoding="utf-8")
    return 1 if "error" in result else 0


if __name__ == "__main__":
    # Under -I the installed vendor directory (or source checkout) is not on sys.path.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    for path in sys.argv[1:]:
        status = run(Path(path))
        if status:
            raise SystemExit(status)
