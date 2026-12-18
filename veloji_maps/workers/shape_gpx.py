"""The child of a large GPX import (S2.13, R57): gpxshape.shape_file, unchanged, into the job folder's result.json.

Started by jobs.start_job as `<Blender's python.exe> -I shape_gpx.py <job folder> <add-on's parent> <add-on>/vendor`;
it imports veloji_maps.<module> and the vendored velojimaps from those folders, never bpy."""

import json
import os
import sys


def main(argv):
    jdir = argv[1]
    sys.path[:0] = argv[2:]
    from velojimaps import draft, gpxshape

    from veloji_maps import jobs
    args = json.load(open(os.path.join(jdir, "job.json"), encoding="utf-8"))["args"]
    jobs.write_json(os.path.join(jdir, "progress.json"), {"phase": "shaping"})
    shaped = gpxshape.shape_file(args["path"], args["mapId"], args["name"], spacing_mm=args["spacingMm"],
                                 privacy_mm=args["privacyMm"], min_route_length_mm=args["minLengthMm"],
                                 start_mm=args["startMm"])
    jobs.write_json(os.path.join(jdir, "result.json"), {
        "ok": shaped.ok, "error": None if shaped.ok else shaped.issues[0]["code"],
        "issues": draft.plain(shaped.issues), "shaping": draft.plain(shaped.shaping), "shapingId": args["mapId"],
        "files": {name: data.decode("utf-8") for name, data in shaped.files.items()}})


if __name__ == "__main__":
    main(sys.argv)
