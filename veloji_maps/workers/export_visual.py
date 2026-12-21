"""Prepare the visual parts of a saved scene in the background export job."""
import json
import os
from pathlib import Path

if __name__ == "__main__":
    import sys
    args = sys.argv[sys.argv.index("--") + 1:]
    sys.path[:0] = args[1:]
    from veloji_maps import jobs
else:
    from .. import jobs


def prepare_splats(blocks, job_folder, *, workers=4, cap_cm=None):
    """Return stored file entries and paths, in authored block, level and piece order."""
    from velojimaps_visual import VisualError, level_worker

    root = Path(job_folder)
    levels = []
    requests = []
    for block_number, block in enumerate(blocks):
        group = []
        for level_number, level in enumerate(block["levels"]):
            directory = root / f"splat-{block_number}-{level_number}"
            directory.mkdir()
            serialized = dict(level)
            if level["path"] is not None:
                serialized["path"] = str(level["path"])
            jobs.write_json(str(directory / "input.json"),
                            {"block": block["name"], "level": serialized, "capCm": cap_cm})
            requests.append(directory)
            group.append(directory)
        levels.append(group)
    try:
        # Amortize Python and NumPy startup over several levels without retaining their arrays.
        size = min(9, max(1, len(requests) // max(workers, 1)))
        batches = [requests[i:i + size] for i in range(0, len(requests), size)]
        jobs.run_children(level_worker.__file__, batches, workers, job_folder=root)
    except RuntimeError:
        for directory in requests:
            result = jobs.read_json(str(directory / "result.json"))
            if result and "error" in result:
                raise VisualError(result["error"], result["detail"]) from None
        raise

    converted = []
    for group in levels:
        block_levels = []
        for directory in group:
            entries = json.loads((directory / "result.json").read_bytes())["entries"]
            block_levels.append([(entry, directory / f"{i}.bin") for i, entry in enumerate(entries)])
        converted.append(block_levels)
    return converted


def cached_levels(blocks, job_folder, cache):
    from velojimaps_visual import cache as recipes, splat
    from velojimaps_visual.build import WrittenFile

    cap = splat.scale_cap_cm()
    pending = []
    output = []
    slots = []
    for block in blocks:
        result = []
        output.append(result)
        for level in block["levels"]:
            count = (level["splats"] + splat.SPLATS_PER_FILE_MAX - 1) // splat.SPLATS_PER_FILE_MAX
            keys = [recipes.splat_key(level["sha256"], n, count, cap) for n in range(count)]
            parts = []
            result.append(parts)
            hits = [cache.lookup(k) for k in keys]
            if all(hits):
                parts.extend(WrittenFile.cached(cache, hit) for hit in hits)
            else:
                pending.append({"name": block["name"], "levels": [level]})
                slots.append((parts, keys))
    if pending:
        workers = int(os.environ.get("VELOJI_EXPORT_WORKERS", "4"))
        converted = prepare_splats(pending, job_folder, workers=workers, cap_cm=cap)
        for (parts, keys), (files,) in zip(slots, converted, strict=True):
            for recipe, (entry, path) in zip(keys, files, strict=True):
                item = cache.put(recipe, WrittenFile(entry, path))
                parts.append(WrittenFile.cached(cache, item))
                path.unlink()
    return output


def _textures(scene, cache, folder):
    from veloji_maps import scene_visual
    for number, image in enumerate(scene_visual.encoded_textures(scene, cache=cache, prepared=True), start=1):
        if (folder / "cancel").exists():
            raise jobs.JobCancelled()
        jobs.write_json(str(folder / "progress.json"), {"phase": "textures", "completed": number})
        yield image


def checked_scene(doc, folder):
    from . import input_hashes
    from velojimaps_visual import VisualError, source
    from veloji_maps import scene_visual

    scene, findings = scene_visual.read(doc, payload=True)
    hashes = input_hashes.read(scene, folder)
    findings.extend(source.check(scene, check_hashes=True, file_digests=hashes))
    for issue in findings:
        if "error" in issue or issue.get("severity") == "error":
            raise VisualError(issue.get("error", issue.get("code")), issue["fix"])
    for texture in scene.textures.values():
        if texture["path"] in hashes:
            texture["sourceHash"] = hashes[texture["path"]]
    return scene


def attach(scene, meshes, built, out, job_folder, cache):
    from velojimaps import compiler, hashing, reader, vrp
    from velojimaps_visual import build, index

    route_files = built["files"]
    profile = reader.read_pack_files(route_files, None, writer=True,
                                     capabilities=vrp.CLIENT_CAPABILITIES | {vrp.OPEN_ROUTE_CAPABILITY}).profile
    route = index.Route(profile.length_mm, profile.east, profile.north, profile.dist_mm, profile.closed_loop)
    progress = str(Path(job_folder) / "progress.json")
    jobs.write_json(progress, {"phase": "splats", "blocks": len(scene.blocks)})
    levels = cached_levels(scene.blocks, job_folder, cache)
    if (job_folder / "cancel").exists():
        raise jobs.JobCancelled()
    jobs.write_json(progress, {"phase": "meshes and textures", "meshes": len(scene.meshes)})
    visual = build.build_scenery(scene, route, out, cache, levels=levels, meshes=meshes,
                                 images=_textures(scene, cache, job_folder))
    files = compiler.with_scenery(route_files, visual.file.entry, visual.file.stored)
    # build_scenery has already written the index and its named files.
    built["files"] = {**route_files, "manifest.json": files["manifest.json"]}
    built["manifestSha256"] = hashing.manifest_sha256(files["manifest.json"])
    return len(visual.files) + 1, visual.document["budget"]["totalBytes"] + len(visual.file.stored)


def run(folder):
    from veloji_maps import api
    from velojimaps_visual import VisualError
    from velojimaps_visual.cache import BuildCache

    try:
        if (folder / "cancel").exists():
            raise jobs.JobCancelled()
        directory, stem = api._blend_paths()
        with BuildCache(Path(directory) / (stem + ".veloji") / "cache") as cache:
            result = api._build_version(folder.name, job_folder=folder, cache=cache)
    except jobs.JobCancelled:
        result = {"ok": False, "error": "cancelled"}
    except VisualError as error:
        result = {"ok": False, "error": error.code, "fix": error.detail, "issues": []}
    jobs.write_json(str(folder / "result.json"), result)


if __name__ == "__main__":
    run(Path(args[0]))
