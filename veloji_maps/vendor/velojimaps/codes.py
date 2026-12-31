"""Outcomes and codes (FIXTURES.md section 6). The codes are part of the additive-only contract (D16 a)."""

LOAD = "load"
UPDATE_REQUIRED = "update_required"
CORRUPT = "corrupt"

UPDATE_REQUIRED_CODES = frozenset({
    "pack_format", "capability", "blob_format", "profile_format", "record_gameplay_unknown", "record_version",
    "object_type", "route_count", "route_open",
})

CORRUPT_CODES = frozenset({
    "json_size", "json_utf8", "json_syntax", "json_duplicate_key", "json_case_variant_key", "json_key", "json_depth",
    "json_null", "json_nul", "json_number", "json_noncanonical", "format", "schema", "hash_format", "hash_manifest",
    "hash_blob", "size_blob", "hash_gameplay", "pin_mismatch", "pin_format", "id_format", "id_duplicate",
    "join_mismatch", "frame_mismatch", "profile_size", "profile_header", "profile_bounds", "profile_order",
    "profile_padding", "profile_reserved", "profile_role", "profile_value",
    "text_rules",  # Python's writer mode only
})

COMPILER_CODES = frozenset({
    "source_json_syntax", "source_json_duplicate_key", "source_format_newer", "field_newer_than_source_format",
    "schema", "unknown_field", "field_not_authorable", "staff_only_field", "decimals_exceeded", "path_invalid",
    "file_missing", "points_columns", "points_row_length", "points_too_close", "points_loop_repeat",
    "object_type_unknown", "object_type_changed", "distance_model_unknown", "start_grid_room", "gate_spacing",
    "route_too_long", "route_too_many_points", "route_density", "route_open_not_supported", "name_rules",
    "name_reserved",
    "internal_error",      # from Draft 3: a compiler bug, never the source's fault (the build report says failed)
    # O47 (design_trackA 6.4, 6.5): a creator build given --min-route-length-m refuses a shorter route. Additive
    # (D16 a); FIXTURES.md section 6 of the format record does not list it yet (no fixture passes the argument).
    "route_too_short",
})

# The GPX shaper (design_trackA 6.4 and 6.5): errors that refuse a GPX, and infos that say what shaping did. It also
# uses the compiler's route_too_long, route_too_many_points and route_too_short, and internal_error for its own bugs.
SHAPE_CODES = frozenset({
    "gpx_not_xml", "gpx_doctype", "gpx_too_few_points", "gpx_elevation_missing", "route_not_loop",
    "start_outside_route",                  # amendment 1 (O51): a start that is not on the loop
    "start_at_recording_start",             # amendment 1: the default start, where the recording began
    "start_at_kept_start",                  # review G1: the default start of a cut recording, its first kept point
    "elevation_gaps_filled", "spacing_raised",
})

# The start move of a stored snapshot (step A11, update_map's moveStartM; velojimaps.startmove): errors that refuse it.
# It also uses internal_error for a snapshot it cannot read (never the creator's fault).
MOVE_CODES = frozenset({
    "move_outside_route",                   # a move of the whole Route or more
    "start_inside_segment",                 # the new start would lie inside a segment's timed stretch
})

# The checks of a compiled route (design_trackA 6.5): warnings, and checks_capped when a check stopped early.
CHECK_CODES = frozenset({
    "comfort_steep", "comfort_sharp_turn", "comfort_kink", "width_step", "uturn", "self_overlap", "elevation_spike",
    "checks_capped",
})

# The visual parts (FV/VISUAL.md section 9; S1.1, S1.8): the checks of every visual file, the gzip profile, each format,
# the scenery index, placement and materials. The checker, the store and the app give the same code for the same
# fixture. None is a reader code: a look never blocks a ride (D8), so the app leaves the file out and the store and the
# checker refuse the version. An unknown visual format is refused with blob_format (above).
VISUAL_CODES = frozenset({
    "stored_too_large", "raw_too_large", "gzip_header", "gzip_flags", "gzip_data", "gzip_size", "gzip_trailing",
    "gzip_crc",
    "splat_header", "splat_version", "splat_count", "splat_size", "splat_header_value", "splat_reserved",
    "splat_position_value", "splat_position_bounds", "splat_rotation_zero", "splat_rotation_value", "splat_pad",
    "splat_scale_value",
    "mesh_header", "mesh_count", "mesh_size", "mesh_value", "mesh_bounds", "mesh_pad", "mesh_index",
    "ktx2_header", "ktx2_kind", "ktx2_size", "ktx2_levels", "ktx2_index", "ktx2_level", "ktx2_level_order",
    "index_too_large", "index_not_canonical", "index_value", "index_schema", "index_unknown", "index_files",
    "index_references", "index_placement", "index_rotation", "index_stretch", "index_lod_order", "index_route_length",
    "index_not_listed", "index_budget_mismatch", "file_platforms", "stretch_order",
    "material_unknown", "material_param", "texture_colour", "texture_too_large",
    "scenery_too_heavy",
})

# The reference writer's and the add-on's refusals while they read visual parts from a scene (S7a), and two warnings.
VISUAL_BUILD_CODES = frozenset({
    "splat_file_missing", "splat_file_hash", "splat_file_count", "image_packed", "matrix_not_similarity", "mesh_ngon",
    "file_not_saved", "hidden_road_no_ground", "texture_encoder_missing", "image_name_twice",
    "splat_file_format",                    # a PLY file the writer cannot read (S3.4.2): not binary little-endian
                                            # float32 by name, a property missing, the data length wrong
})
VISUAL_WARNING_CODES = frozenset({"keys.unknown", "cache_in_synced_folder"})

# The app's download codes (S6, FV/DELIVERY.md section 2): telemetry, never a refusal of a ride.
APP_DOWNLOAD_CODES = frozenset({"optional_skipped", "cache_missing", "links_stalled"})


class Outcome:
    """What a reader decides: load (with the items it skipped), update_required or corrupt (with a code)."""

    __slots__ = ("result", "code", "skipped")

    def __init__(self, result, code=None, skipped=()):
        if result == LOAD:
            assert code is None
        elif result == UPDATE_REQUIRED:
            assert code in UPDATE_REQUIRED_CODES, code
        elif result == CORRUPT:
            assert code in CORRUPT_CODES, code
        else:
            raise ValueError(result)
        self.result = result
        self.code = code
        self.skipped = tuple(sorted(set(skipped)))

    def to_json(self):
        out = {"result": self.result}
        if self.code is not None:
            out["code"] = self.code
        if self.skipped:
            out["skipped"] = list(self.skipped)
        return out

    @staticmethod
    def from_json(value):
        return Outcome(value["result"], value.get("code"), value.get("skipped", ()))

    def same_as(self, other):
        """FIXTURES.md section 1: result and code exactly, skipped as a set."""
        return self.result == other.result and self.code == other.code and set(self.skipped) == set(other.skipped)

    def __eq__(self, other):
        return isinstance(other, Outcome) and self.same_as(other)

    def __hash__(self):
        return hash((self.result, self.code, self.skipped))

    def __repr__(self):
        return f"Outcome({self.result!r}, {self.code!r}, {list(self.skipped)!r})"


def load(skipped=()):
    return Outcome(LOAD, None, skipped)


def update_required(code):
    return Outcome(UPDATE_REQUIRED, code)


def corrupt(code):
    return Outcome(CORRUPT, code)


class Refusal(Exception):
    """Raised inside a reader to stop at the first failing step with its outcome."""

    def __init__(self, outcome, detail=""):
        super().__init__(f"{outcome.result} {outcome.code}: {detail}" if detail else f"{outcome.result} {outcome.code}")
        self.outcome = outcome
        self.detail = detail


def refuse_corrupt(code, detail=""):
    raise Refusal(corrupt(code), detail)


def refuse_update(code, detail=""):
    raise Refusal(update_required(code), detail)


# The store's door and the intake (FV/INTAKE.md section 5; S1.20): the codes the store gives besides the reader's, the
# compiler's, the visual parts' and the rows of spec/route_rules.json. Some are today's map-service codes, which the new
# calls keep (rate_limited, temporarily_unavailable, not_found, writes_paused, map_taken_down, map_hidden, quota_maps,
# quota_bytes, map_in_use, restore_expired, restore_not_allowed, revision_not_built, revision_withdrawn,
# current_changed). Each has one refusal with its HTTP status and fix text in spec/protocol.examples.json, the shared
# list (S4a.4, R160). Only added, never renamed or removed.
STORE_CODES = frozenset({
    "intake_closed", "writes_paused", "caller_unknown", "rate_limited", "request_invalid", "temporarily_unavailable",
    "not_found", "staff_only", "map_taken_down", "map_hidden", "quota_maps",
    "intake_open", "intake_limit", "quota_versions", "builder_outdated",
    "quota_version_files", "quota_version_bytes", "quota_uploads", "quota_bytes",
    "intake_expired", "intake_state", "file_unlisted", "file_unnamed", "manifest_pin", "dist_model_mismatch",
    "map_in_use", "restore_expired", "restore_not_allowed", "revision_not_built", "revision_withdrawn",
    "current_changed",
})
