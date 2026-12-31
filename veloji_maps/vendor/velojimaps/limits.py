"""Every limit a v1 reader enforces (DOORS.md D23), and the compiler's caps for creators (validation policy, D16 b).

The reader limits never change for v1 apps. Content beyond them needs a new capability; a v1 reader that meets it
anyway reports it corrupt. The creator caps may tighten for new builds and stay at or below the reader limits.
"""

# --- Every manifest version (D5) ---
MANIFEST_MAX_BYTES = 1024 * 1024
MANIFEST_MAX_DEPTH = 16          # the root object is depth 1
MAX_SAFE_INTEGER = 2 ** 53 - 1   # integers in a manifest: +/-(2^53-1); larger values are written as strings

# --- packFormat 1 ---
BLOBS_MAX = 4096
OBJECTS_MAX = 1024
LAYERS_MAX = 1024
ROUTES_MAX = 1                   # 64 with core.multiroute@1, which v1 does not know
ROUTES_SCHEMA_MAX = 64           # manifest.schema.json routes maxItems
ATTRIBUTION_MAX = 32
CAPABILITIES_MAX = 256
CAPABILITY_MAX_CHARS = 64
LOCALES_MAX = 32                 # per name or description; extra entries are skipped, never refused
LOCALE_MAX_CHARS = 35            # a locale tag (manifest.schema.json $defs.locale maxLength; D13)
NAME_MAX_CHARS = 64              # rider-visible names: longer ones are shown cut, never refused
DESCRIPTION_MAX_CHARS = 500
NAME_SCHEMA_MAX_LENGTH = 128     # manifest.schema.json maxLength of a name value (set loose on purpose)
DESCRIPTION_SCHEMA_MAX_LENGTH = 1000
ATTRIBUTION_TEXT_MAX = 200
PLATFORMS_MAX = 16

# --- vrp@1 (ROUTE_PROFILE.md) ---
PROFILE_MAX_BYTES = 4 * 1024 * 1024
POINTS_MIN_OPEN = 2
POINTS_MIN_CLOSED = 3
POINTS_MAX = 100_000
LENGTH_MAX_MM = 150_000_000
HORIZONTAL_MAX_MM = 500_000_000  # |east|, |north| from the origin
UP_MAX_MM = 10_000_000           # |up|
POINT_SPACING_MIN_MM = 10        # in 3D
RIDE_WIDTH_MIN_MM = 1
RIDE_WIDTH_MAX_MM = 50_000
RIDE_HALF_WIDTH_MIN_MM = 500
RIDE_HALF_WIDTH_MAX_MM = 20_000
PAVEMENT_MIN_MM = 0
PAVEMENT_MAX_MM = 20_000
PROFILE_OBJECTS_MIN = 1
PROFILE_OBJECTS_MAX = 1024
ROUTE_ID_MAX_CHARS = 32
TYPE_KEY_MAX_CHARS = 64
HEIGHT_DATUM_MAX_CHARS = 32
NAME_LOCALE_MIN, NAME_LOCALE_MAX = 2, 35
NAME_BYTES_MIN, NAME_BYTES_MAX = 1, 256
STEERING_RANGES = (
    ("gapMm", 0, 10_000),
    ("lookAheadTimeMs", 0, 60_000),
    ("lookAheadMinMm", 0, 1_000_000),
    ("returnRateMilliDegPerM", 0, 1_000_000),
    ("returnMaxAngleMilliDeg", 0, 90_000),
    ("referenceBehindMm", 0, 1_000_000),
    ("referenceAheadMm", 0, 1_000_000),
    ("referenceAheadTimeMs", 0, 60_000),
)
FRAME_EASTING_MIN_MM, FRAME_EASTING_MAX_MM = 100_000_000, 900_000_000
FRAME_NORTHING_MIN_MM, FRAME_NORTHING_MAX_MM = 0, 10_000_000_000
SCALE_MIN_PPB, SCALE_MAX_PPB = 500_000_000, 2_000_000_000

# --- core.segment@1 ---
SEGMENTS_MAX = 64

# --- D19 ---
APP_TOKENS_MAX = 256
PIN_COMPACT_MAX_CHARS = 512

# --- Visual files (FV/VISUAL.md sections 1 to 5, S1.9b): the numbers spec/visual_limits.json also holds, held equal by
# tests/test_visual_limits.py. The app's residency limits, one map's visual bytes and the splat scale cap are only in
# that file, read at run time. ---
VISUAL_FILE_STORED_MAX = 16 * 1024 * 1024     # fileStoredBytesMax: a visual file as stored
VISUAL_FILE_RAW_MAX = 32 * 1024 * 1024        # fileRawBytesMax: a visual file after decoding
SCENERY_INDEX_RAW_MAX = 1024 * 1024           # indexRawBytesMax: the scenery index vscn@1 after decoding
SCENERY_INDEX_FILES_MAX = 4096                # indexFilesMax
SPLAT_BLOCKS_MAX = 1024                       # splatBlocksMax
SPLAT_LODS_MAX = 4                            # lodsPerBlockMax
SPLATS_PER_FILE_MAX = 500_000                 # splatsPerFileMax (R40)
TEXTURE_SIDE_MAX = 8192                       # textureSideMax
MESH_VERTICES_MAX = 262_144                   # meshVerticesMax
MESH_INDICES_MAX = 1_048_576                  # meshIndicesMax

# --- Bounds of this tool on input it reads (not format rules; they keep memory and time bounded) ---
SOURCE_MAP_MAX_BYTES = 1024 * 1024        # map.json (map.source.schema.json x-rule)
SOURCE_FILE_MAX_BYTES = 32 * 1024 * 1024  # any other file of a source snapshot (M9)
SOURCE_MAX_DEPTH = 64                     # JSON nesting in a source file, checked before parsing
SOURCE_MAX_FILES = 256                    # files listed in a source snapshot folder
SOURCE_MAX_DIR_DEPTH = 4                  # sourceFileName allows four levels
CSV_MAX_BYTES = 32 * 1024 * 1024          # a legacy route CSV
LEGACY_SETTINGS_MAX_BYTES = 8 * 1024 * 1024

# --- Compiler caps for creators: validation policy (D16 b, ROUTE_PROFILE.md section 7) ---
CREATOR_LENGTH_MAX_MM = 50_000_000
CREATOR_LENGTH_MIN_MM = 400_000           # O47: a creator's Route is at least 400 m (the shaper's default; an argument)
CREATOR_POINTS_MAX = 20_000
CREATOR_RIDE_WIDTH_MIN_MM = 1_000
CREATOR_RIDE_WIDTH_MAX_MM = 20_000
OPEN_ROUTE_START_MIN_MM = 20_000          # room behind the start gate on an open route
GATE_CLEARANCE_MM = 5_000                 # SpawnGateClearance, BRouteStartComponent.cpp:18

# --- The GPX shaper (design_trackA 6.4; validation policy, D16 b). Its bounds on the untrusted file it reads ---
GPX_MAX_BYTES = 10 * 1024 * 1024          # checked before parsing (M9)
GPX_MAX_POINTS = 200_000                  # track or route points read; the next one stops the parser
GPX_MAX_DEPTH = 32                        # element nesting, the root element is 1
GPX_MAX_ATTRIBUTES = 64                   # on one element
GPX_MAX_ATTRIBUTE_CHARS = 4096            # one attribute value
GPX_MAX_NAMES = 1_000                     # distinct element names, and distinct attribute names, in one file
GPX_NUMBER_MAX_CHARS = 32                 # lat, lon, ele: an xsd:decimal text
GPX_MIN_POINTS = 50                       # usable points after cleaning
GPX_ELE_MIN_MM, GPX_ELE_MAX_MM = -500_000, 9_000_000     # a height outside counts as missing
GPX_SAME_POINT_MM = 50                    # consecutive points closer than 5 cm (horizontal) are one point
GPX_LOOP_CLOSE_MM = 50_000                # ends within 50 m: a loop
GPX_ELEVATION_GAP_MAX_MM = 500_000        # a longer gap without heights is refused
GPX_ELEVATION_MISSING_MAX_PERCENT = 20    # of the length
GPX_EXTENT_LAT_MAX_NDEG = 300_000_000     # 0.3 degree: a loop that spans more is longer than 50 km
GPX_EXTENT_LON_MAX_NDEG = 3_000_000_000   # 3 degrees: the same up to 84 degrees of latitude
SHAPE_SPACING_MIN_MM, SHAPE_SPACING_MAX_MM = 500, 50_000   # map.source.schema.json shapedFrom.spacingM
SHAPE_SPACING_STEP_MM = 500               # the spacing grows in 0.5 m steps to fit CREATOR_POINTS_MAX
SHAPE_PRIVACY_MAX_MM = 10_000_000         # map.source.schema.json shapedFrom.trimmedM
SHAPE_TURN_DEGREES = 20                   # a point that turns more is kept (RouteConverter's --keep-shape)
SHAPE_SMOOTHING_SIGMA_MM = 10_000         # Gaussian smoothing of the heights (M17)
SHAPE_LINE_SIGMA_MM = 3_000               # Gaussian smoothing of the line itself (shaper 1.4.0)
SHAPE_LINE_SHIFT_MAX_MM = 500             # no point of the line moves further than this

# --- The ride widths a tool writes (a comfort rule, no format rule) ---
RIDE_WIDTH_RAMP_MM_PER_M = 40             # 4 cm of width for each metre ridden turns nobody's view
