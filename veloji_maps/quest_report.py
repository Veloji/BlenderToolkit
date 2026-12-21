"""Protocol 1. Only validated fields from the two small creator reports may reach Blender."""

import json
import math


class Refused(Exception):
    def __init__(self, error, fix):
        self.result = {"ok": False, "error": error, "fix": fix}
        super().__init__(error)


def _members(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def _document(data):
    try:
        doc = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_members)
        if isinstance(doc, dict) and type(doc.get("protocol")) is int and doc["protocol"] == 1:
            return doc
    except (ValueError, RecursionError):
        pass
    return {}


def capabilities(data):
    doc = _document(data) if data else {}
    if not any(doc.get(name) is True for name in ("preview", "benchmark")):
        raise Refused("quest_update_required",
                      "Install a Veloji release with Creator support from the Store. Open it once, quit and retry.")
    return {"ok": True, "protocol": 1, "preview": doc.get("preview") is True,
            "benchmark": doc.get("benchmark") is True}


def _number(value, *, optional=False, integer=False, positive=False):
    if optional and value is None:
        return None
    if (type(value) not in (int, float) or integer and type(value) is not int
            or not math.isfinite(value) or value < 0 or value == 0 and positive):
        raise ValueError("invalid metric")
    return value


def _metrics(m):
    stretches = m["stretches"]
    if not isinstance(stretches, list) or len(stretches) != 4:
        raise ValueError("incomplete benchmark")
    clean = {"frames": _number(m["frames"], integer=True, positive=True),
             "seconds": _number(m["seconds"], positive=True),
             "fps": _number(m["fps"], positive=True),
             "gpuP95Ms": _number(m["gpuP95Ms"], optional=True),
             "frameP99Ms": _number(m["frameP99Ms"]),
             "longFrames": _number(m["longFrames"], integer=True),
             "droppedFrames": _number(m["droppedFrames"], integer=True, optional=True),
             "stretches": [{"fromM": _number(row["fromM"]), "toM": _number(row["toM"]),
                            "fps": _number(row["fps"], positive=True),
                            "gpuP95Ms": _number(row["gpuP95Ms"], optional=True)} for row in stretches]}
    if clean["longFrames"] > clean["frames"]:
        raise ValueError("invalid frame counts")
    if "peakMemoryMiB" in m:
        clean["peakMemoryMiB"] = _number(m["peakMemoryMiB"], optional=True)
    return clean


def parse(data, launch, mode, digest):
    doc = _document(data)
    status = doc.get("status")
    if doc.get("launchId") != launch or doc.get("mode") != mode:
        raise Refused("quest_report_invalid", "The Quest report does not match this launch. Quit Veloji and retry.")
    actual = doc.get("manifestSha256")
    if actual != digest and not (status == "failed" and actual == ""):
        raise Refused("quest_wrong_build", "Veloji did not confirm this exact build. Quit it and rebuild the map.")
    if status == "failed":
        # A report is an untrusted file. Only our own messages reach the agent and the UI.
        code = doc.get("code")
        if code in ("creator_rider_missing", "benchmark_match_wait", "benchmark_route_wait", "benchmark_bike_wait"):
            raise Refused("quest_rider_missing", "The local rider was not ready. Check the Veloji update before trying again.")
        if code == "benchmark_rider_timeout":
            raise Refused("quest_rider_timeout", "The local rider never became ready. Check Veloji and close system panels before retrying.")
        if code in ("benchmark_interrupted", "interrupted"):
            raise Refused("quest_interrupted", "Keep Quest awake at Home before retrying. Leave the headset off during Benchmark.")
        if code == "manifest_mismatch":
            raise Refused("quest_wrong_build", "Veloji found a different map. Save, rebuild and retry.")
        if code == "scenery_unavailable":
            raise Refused("quest_scenery_unavailable", "Veloji could not load the scenery. Check the client version and rebuild the map.")
        if code in ("not_solo", "bad_request"):
            raise Refused("quest_local_only", "Quit Veloji. Start a new local test from Quest Home using the add-on.")
        raise Refused("quest_client_refused", "Veloji refused the run. Check the map and client version, then retry.")
    if status != "loaded" and not (mode == "benchmark" and status == "complete"):
        raise Refused("quest_report_invalid", "Check the Veloji version and retry from Home.")
    result = {"ok": True, "mode": mode, "launchId": launch, "manifestSha256": digest, "status": status}
    if status == "complete":
        try:
            result["metrics"] = _metrics(doc["metrics"])
        except (KeyError, ValueError, TypeError, OverflowError):
            raise Refused("quest_metrics_invalid", "The benchmark report is incomplete. Run it again.") from None
    return result
