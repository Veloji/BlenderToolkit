"""spec/unicode14_ranges.json (stage S4, S4a.9): the frozen Unicode 14.0 tables of the name rules as a spec table, so
that a second implementation (map-service's C# port of velojimaps/textrules.py, TextRules14) reads the same ranges
from one file and never from its own runtime's newer Unicode data: the code points unassigned in Unicode 14.0
(velojimaps.unicode14.UNASSIGNED_RANGES, noncharacters included), its marks (MARK_RANGES), and the writer's forbidden
characters (textrules.FORBIDDEN_RANGES), each a list of inclusive [first, last] ranges, plus the space separators and
the invisible letters of the blank test.

Its member "nfc" holds what the writer check's NFC test (textrules.character_problem's "not NFC") needs, for the
characters assigned in Unicode 14.0 only, because a second implementation may have no normalisation of its own
(map-service runs with .NET's invariant globalization, where IsNormalized answers true for a text in NFD): the
canonical combining classes other than 0 as [first, last, class] runs, the canonical decomposition mappings as
[code, first, second?] (one level; the Hangul syllables are algorithmic and not listed) and the primary composites as
[first, second, composite] (the two-character mappings whose character is its own NFC, so the composition exclusions
are left out). The Unicode normalization stability policy keeps these values for every character assigned in 14.0,
so every interpreter with Unicode 14.0 or later gives the same table; tests/test_unicode_table.py holds an NFC test
built on it equal to unicodedata.is_normalized.

build() gives the bytes, canonical JSON; tests/test_unicode_table.py holds the spec file equal to it; mapc.py
unicode14-ranges --out <file> writes them.
"""

import unicodedata

from velojimaps import canonjson, textrules, unicode14

FORMAT = "veloji.unicode14Ranges"

HANGUL_FIRST = 0xAC00
HANGUL_LAST = 0xD7A3


def _version(text):
    return tuple(int(part) for part in text.split("."))


def nfc_tables():
    """The NFC data of the characters assigned in Unicode 14.0: combiningClasses, compositions, decompositions."""
    if _version(unicodedata.unidata_version) < (14, 0, 0):
        raise RuntimeError("the NFC tables need an interpreter with Unicode 14.0 or later, this one has "
                           + unicodedata.unidata_version)
    classes, compositions, decompositions = [], [], []
    for code in range(0x110000):
        if 0xD800 <= code <= 0xDFFF:
            continue
        char = chr(code)
        if textrules.is_unassigned(char):
            continue
        ccc = unicodedata.combining(char)
        if ccc:
            if classes and classes[-1][1] == code - 1 and classes[-1][2] == ccc:
                classes[-1][1] = code
            else:
                classes.append([code, code, ccc])
        if HANGUL_FIRST <= code <= HANGUL_LAST:
            continue
        mapping = unicodedata.decomposition(char)
        if not mapping or mapping.startswith("<"):
            continue
        parts = [int(part, 16) for part in mapping.split()]
        decompositions.append([code] + parts)
        if len(parts) == 2 and unicodedata.normalize("NFC", char) == char:
            compositions.append([parts[0], parts[1], code])
    compositions.sort()
    return {"combiningClasses": classes, "compositions": compositions, "decompositions": decompositions}


def build():
    return canonjson.dumps({
        "about": "the frozen Unicode 14.0 tables of the name and text rules (the characters assigned, the marks, the "
                 "space separators, the invisible letters, the forbidden characters and the data of NFC), for every "
                 "implementation of the text rules",
        "forbidden": [[a, b] for a, b in textrules.FORBIDDEN_RANGES],
        "format": FORMAT,
        "invisibleLetters": sorted(ord(c) for c in textrules.INVISIBLE_LETTERS),
        "marks": [[a, b] for a, b in unicode14.MARK_RANGES],
        "nfc": nfc_tables(),
        "spaceSeparators": sorted(ord(c) for c in textrules.SPACE_SEPARATORS),
        "unassigned": [[a, b] for a, b in unicode14.UNASSIGNED_RANGES],
        "unicodeVersion": "14.0.0",
        "version": 1,
    })
