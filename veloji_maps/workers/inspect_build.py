"""Decode a saved version outside Blender's UI process."""
import os
import sys


def main(argv):
    directory = argv[1]
    sys.path[:0] = argv[2:]
    from veloji_maps import jobs
    from velojimaps.visual import check
    from velojimaps_visual import unpack2

    args = jobs.read_json(os.path.join(directory, "job.json"))["args"]
    jobs.write_json(os.path.join(directory, "progress.json"), {"phase": "checking"})
    try:
        result = {"ok": True, "scenery": check.inspect(args["folder"], unpack2.unpack)}
    except check.Refused as error:
        result = {"ok": False, "error": error.code, "fix": "Rebuild the version and check its files."}
    jobs.write_json(os.path.join(directory, "result.json"), result)


if __name__ == "__main__":
    main(sys.argv)
