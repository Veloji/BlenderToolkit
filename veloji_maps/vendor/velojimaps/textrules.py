"""Rider-visible text (names, descriptions, credits): the reader's strip table (DOORS.md D5) and the compiler's name
rules (ROUTE_PROFILE.md 7, OPEN.md Q6 and Q8, Q21).

Readers (Python's --as-reader and the C++ readers) carry no Unicode data but READER_STRIP_RANGES, DOORS.md D5's strip
table, frozen for every v1 reader: they never normalise and never check assignment. A rider-visible string is shown
with the table's characters removed, then cut (a name to 64 Unicode scalar values, a description to 500; a credit is
never cut); it is listed text:<pointer> when that changed it. Lengths are len() of the Python string, which counts
scalar values.

The compiler and Python's writer check (--as-writer, text_rules) keep the wider rules: NFC as Unicode 14.0 defines it;
1 to 64 scalar values after NFC; not blank (one character at least that is not a space separator, not a mark of
Unicode 14.0 and not one of U+115F, U+1160, U+2800, U+3164, U+FFA0); only characters assigned in Unicode 14.0 (the
frozen table in unicode14.py: NFC of later characters differs between interpreters); no character of FORBIDDEN_RANGES
(General_Category Cc, Cf, Cs, Co, Zl and Zp of Unicode 15.1, the strip table plus U+200C, U+200D and the tag
characters U+E0020-E007F, which v1 compilers refuse until OPEN.md Q21 is answered). The Unicode version is compiler
policy (D5, D16 b), not a door. Reserved words, the same for every author (the compiler checks them in creator builds;
the one rule table holds them): Veloji, AiRO, Official, Olympic and Paralympic as whole words, ignoring ASCII case: the
character before and the character after (if any) are not ASCII letters or digits (ROUTE_PROFILE.md 7; OPEN.md Q6).
"""

import bisect
import re
import unicodedata

from velojimaps.unicode14 import MARK_RANGES, UNASSIGNED_RANGES

# Unicode 15.1 Cc, Cf, Cs, Co, Zl, Zp as inclusive ranges, sorted: the compiler and the writer check refuse these.
FORBIDDEN_RANGES = (
    (0x0000, 0x001F), (0x007F, 0x009F), (0x00AD, 0x00AD), (0x0600, 0x0605), (0x061C, 0x061C), (0x06DD, 0x06DD),
    (0x070F, 0x070F), (0x0890, 0x0891), (0x08E2, 0x08E2), (0x180E, 0x180E), (0x200B, 0x200F), (0x2028, 0x202E),
    (0x2060, 0x2064), (0x2066, 0x206F), (0xD800, 0xF8FF), (0xFEFF, 0xFEFF), (0xFFF9, 0xFFFB), (0x110BD, 0x110BD),
    (0x110CD, 0x110CD), (0x13430, 0x1343F), (0x1BCA0, 0x1BCA3), (0x1D173, 0x1D17A), (0xE0001, 0xE0001),
    (0xE0020, 0xE007F), (0xF0000, 0xFFFFD), (0x100000, 0x10FFFD),
)

# DOORS.md D5's strip table, frozen for every v1 reader: FORBIDDEN_RANGES without U+200C ZERO WIDTH NON-JOINER,
# U+200D ZERO WIDTH JOINER and the tag characters U+E0020-E007F (26 ranges, 139,655 code points).
READER_STRIP_RANGES = (
    (0x0000, 0x001F), (0x007F, 0x009F), (0x00AD, 0x00AD), (0x0600, 0x0605), (0x061C, 0x061C), (0x06DD, 0x06DD),
    (0x070F, 0x070F), (0x0890, 0x0891), (0x08E2, 0x08E2), (0x180E, 0x180E), (0x200B, 0x200B), (0x200E, 0x200F),
    (0x2028, 0x202E), (0x2060, 0x2064), (0x2066, 0x206F), (0xD800, 0xF8FF), (0xFEFF, 0xFEFF), (0xFFF9, 0xFFFB),
    (0x110BD, 0x110BD), (0x110CD, 0x110CD), (0x13430, 0x1343F), (0x1BCA0, 0x1BCA3), (0x1D173, 0x1D17A),
    (0xE0001, 0xE0001), (0xF0000, 0xFFFFD), (0x100000, 0x10FFFD),
)

# The blank test of the name rules (ROUTE_PROFILE.md 7): the 17 space separators (Zs) of Unicode 14.0, the marks
# (MARK_RANGES) and five characters that render as nothing.
SPACE_SEPARATORS = frozenset("\u0020\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009"
                             "\u200a\u202f\u205f\u3000")
INVISIBLE_LETTERS = frozenset("\u115f\u1160\u2800\u3164\uffa0")

RESERVED = ("veloji", "airo", "official", "olympic", "paralympic")
RESERVED_WORDS = re.compile(r"(?<![0-9A-Za-z])(" + "|".join(RESERVED) + r")(?![0-9A-Za-z])", re.IGNORECASE | re.ASCII)


def _in(ranges, starts, char):
    code = ord(char)
    i = bisect.bisect_right(starts, code) - 1
    return i >= 0 and ranges[i][0] <= code <= ranges[i][1]


_FORBIDDEN_STARTS = [start for start, _ in FORBIDDEN_RANGES]
_STRIP_STARTS = [start for start, _ in READER_STRIP_RANGES]
_UNASSIGNED_STARTS = [start for start, _ in UNASSIGNED_RANGES]
_MARK_STARTS = [start for start, _ in MARK_RANGES]


def is_forbidden(char):
    return _in(FORBIDDEN_RANGES, _FORBIDDEN_STARTS, char)


def has_forbidden(text):
    return any(is_forbidden(c) for c in text)


def is_strip(char):
    return _in(READER_STRIP_RANGES, _STRIP_STARTS, char)


def has_strip(text):
    return any(is_strip(c) for c in text)


def is_unassigned(char):
    """Whether a character is unassigned in Unicode 14.0 (noncharacters included)."""
    return _in(UNASSIGNED_RANGES, _UNASSIGNED_STARTS, char)


def has_unassigned(text):
    return any(is_unassigned(c) for c in text)


def is_mark(char):
    """Whether a character is a mark (General_Category Mn, Mc or Me) in Unicode 14.0."""
    return _in(MARK_RANGES, _MARK_STARTS, char)


def is_blank(text):
    """True when no character is visible: every one a space separator, a mark or one of the invisible letters."""
    return all(c in SPACE_SEPARATORS or c in INVISIBLE_LETTERS or is_mark(c) for c in text)


def nfc(text):
    return unicodedata.normalize("NFC", text)


def character_problem(text):
    """None when every character follows the compiler's character rules (assigned in Unicode 14.0, none of
    FORBIDDEN_RANGES) and the text is NFC, else a short reason (never the text itself). For credit texts."""
    if has_unassigned(text):          # first: is_normalized is the same on every interpreter only for 14.0 characters
        return "unassigned character"
    if has_forbidden(text):
        return "forbidden character"
    if not unicodedata.is_normalized("NFC", text):
        return "not NFC"
    return None


def name_problem(text, max_chars):
    """None when `text` (already NFC) follows the name rules, else a short reason (never the text itself)."""
    if not text:
        return "empty"
    if has_unassigned(text):
        return "unassigned character"
    if len(text) > max_chars:
        return "too long"
    if has_forbidden(text):
        return "forbidden character"
    if is_blank(text):
        return "blank"
    return None


def writer_text_problem(text, max_chars):
    """What Python's writer check refuses in a manifest name or description (text_rules): anything a compiler never
    writes, the name rules applied to the stored text and the text not in NFC."""
    return name_problem(text, max_chars) or character_problem(text)


def is_reserved(text):
    return RESERVED_WORDS.search(text) is not None


def reader_needs_sanitising(text, max_chars):
    """Whether a reader shows this manifest string changed (a character of the strip table removed, or cut to
    max_chars scalar values): it is then listed text:<pointer>. The pack still loads."""
    return len(text) > max_chars or has_strip(text)


def sanitised(text, max_chars):
    """What a reader shows: the strip table's characters removed, then cut to max_chars scalar values. No NFC."""
    return "".join(c for c in text if not is_strip(c))[:max_chars]
