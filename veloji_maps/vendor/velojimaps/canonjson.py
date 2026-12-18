"""Canonical JSON (DOORS.md D5) and a strict JSON parser.

Writer: RFC 8785 (JCS) restricted further: no whitespace, object members sorted by key in byte order, strings escaped
only for '"', '\\' and U+0001-U+001F (\\b \\f \\n \\r \\t short forms, \\u00xx in lowercase hex for the rest; U+0000
as \\u0000), '/' and non-ASCII never escaped, integers only within +/-(2^53-1), no trailing newline. It is written out
here character by character instead of relying on json.dumps, so that nothing depends on the interpreter's choices.

Parser: the D5 recipe. The bytes are decoded with raw.decode("utf-8") (strict: it refuses invalid and overlong
sequences, encoded surrogates and anything above U+10FFFF) before json.loads ever sees them, because json.loads on
bytes accepts UTF-16, UTF-32, a dropped byte-order mark and encoded surrogates. Nesting depth is measured by a linear
scan before parsing, so json.loads never recurses deeper than the limit. Numbers are kept as their text (Num) and
converted only by the caller, so a 400-digit integer is refused by its length and no float is ever made.
"""

import json
import re

from velojimaps.limits import MAX_SAFE_INTEGER


class Num:
    """A JSON number exactly as written. `integral` is False when the text has a fraction or an exponent."""

    __slots__ = ("text", "integral")

    def __init__(self, text, integral):
        self.text = text
        self.integral = integral

    def __repr__(self):
        return f"Num({self.text!r})"


class Raw:
    """Text the writer emits verbatim. Used only by the fixture generator to write deliberately broken JSON."""

    __slots__ = ("text",)

    def __init__(self, text):
        self.text = text


_SHORT_ESCAPES = {'"': '\\"', "\\": "\\\\", "\b": "\\b", "\f": "\\f", "\n": "\\n", "\r": "\\r", "\t": "\\t"}
_NEEDS_ESCAPE = re.compile(r'["\\\x00-\x1f]')
_SURROGATE = re.compile("[\ud800-\udfff]")


def _escape_char(match):
    char = match.group(0)
    return _SHORT_ESCAPES.get(char) or "\\u%04x" % ord(char)


def dump_string(value):
    if _SURROGATE.search(value):
        raise ValueError("a lone surrogate has no UTF-8 spelling")
    return '"' + _NEEDS_ESCAPE.sub(_escape_char, value) + '"'


def _key_order(key):
    return key.encode("utf-8")


def _emit(value, out, allow_raw, depth):
    if depth > 10_000:
        raise ValueError("nested too deep to write")
    if isinstance(value, bool):
        out.append("true" if value else "false")
    elif isinstance(value, int):
        if not -MAX_SAFE_INTEGER <= value <= MAX_SAFE_INTEGER:
            raise ValueError("integer beyond +/-(2^53-1): write it as a decimal string")
        out.append(str(value))
    elif isinstance(value, str):
        out.append(dump_string(value))
    elif isinstance(value, dict):
        out.append("{")
        first = True
        for key in sorted(value, key=lambda k: _key_order(k) if isinstance(k, str) else b""):
            if not isinstance(key, str) or any(not 0x20 <= ord(c) <= 0x7E for c in key):
                raise ValueError("object keys are printable ASCII")
            if not first:
                out.append(",")
            first = False
            out.append(dump_string(key))
            out.append(":")
            _emit(value[key], out, allow_raw, depth + 1)
        out.append("}")
    elif isinstance(value, (list, tuple)):
        out.append("[")
        for index, item in enumerate(value):
            if index:
                out.append(",")
            _emit(item, out, allow_raw, depth + 1)
        out.append("]")
    elif allow_raw and isinstance(value, Raw):
        out.append(value.text)
    elif allow_raw and value is None:
        out.append("null")
    else:
        raise ValueError(f"no canonical spelling for {type(value).__name__}")


def dumps(value, allow_raw=False):
    """The canonical bytes of `value` (dict, list, str, int, bool). allow_raw: also Raw text and None, for fixtures."""
    out = []
    _emit(value, out, allow_raw, 0)
    return "".join(out).encode("utf-8")


def dumps_pretty(value):
    """Indented JSON for files people read (sources written by the legacy importer): keys sorted by bytes, arrays of
    scalars on one line, Raw number text kept as it is, a final line feed. Deterministic, never hashed as a pack."""
    return (_pretty(value, 0) + "\n").encode("utf-8")


def _pretty(value, indent):
    pad = "  " * indent
    if isinstance(value, dict):
        if not value:
            return "{}"
        items = [pad + "  " + dump_string(key) + ": " + _pretty(value[key], indent + 1)
                 for key in sorted(value, key=_key_order)]
        return "{\n" + ",\n".join(items) + "\n" + pad + "}"
    if isinstance(value, (list, tuple)):
        if not value:
            return "[]"
        if all(not isinstance(item, (dict, list, tuple)) for item in value):
            return "[" + ", ".join(_pretty(item, 0) for item in value) + "]"
        return "[\n" + ",\n".join(pad + "  " + _pretty(item, indent + 1) for item in value) + "\n" + pad + "]"
    return dumps(value, allow_raw=True).decode("utf-8")


# --- Strict parsing ---------------------------------------------------------------------------------------------

class JsonProblem(Exception):
    """A defect found while parsing; `kind` is one of: utf8, bom, syntax, depth, duplicate_key, case_variant_key,
    key, null, nul. The caller maps the kind to its own code (manifest or source)."""

    def __init__(self, kind, detail=""):
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind = kind
        self.detail = detail


# Strings are skipped whole (possessive, so no backtracking); brackets outside strings are counted.
_SCAN = re.compile(r'"(?:[^"\\]++|\\.)*+"?|[\[\]{}]', re.DOTALL)


def max_depth(text, limit):
    """The deepest bracket nesting in `text`, counting the root container as 1; stops early beyond `limit`."""
    depth = deepest = 0
    for match in _SCAN.finditer(text):
        token = match.group(0)
        if token in "[{":
            depth += 1
            if depth > deepest:
                deepest = depth
                if deepest > limit:
                    return deepest
        elif token in "]}":
            depth -= 1
    return deepest


def _reject_constant(name):
    raise JsonProblem("syntax", f"{name} is not JSON")


def loads(raw, depth_limit, keys_ascii_unique_case=True, reject_null=True, reject_nul=True, max_values=None):
    """Parse UTF-8 bytes strictly. Returns the tree with Num for numbers. Raises JsonProblem.

    keys_ascii_unique_case: object keys must be printable ASCII with no two differing only in ASCII case (manifests).
    Duplicate keys are always refused. reject_null / reject_nul: refuse null and U+0000 in strings (manifests).
    max_values: refuse (as 'size') a document with more commas than this, before parsing (bounds memory)."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise JsonProblem("utf8", f"at byte {error.start}") from None
    if text.startswith("\ufeff"):
        raise JsonProblem("bom")
    if max_depth(text, depth_limit) > depth_limit:
        raise JsonProblem("depth")
    if max_values is not None and text.count(",") > max_values:
        raise JsonProblem("size")

    def pairs_hook(pairs):
        seen = {}
        folded = set()
        for key, _ in pairs:
            if key in seen:
                raise JsonProblem("duplicate_key")
            seen[key] = True
            if keys_ascii_unique_case:
                if any(not 0x20 <= ord(c) <= 0x7E for c in key):
                    raise JsonProblem("key")
                lower = key.lower()
                if lower in folded:
                    raise JsonProblem("case_variant_key")
                folded.add(lower)
        return dict(pairs)

    try:
        tree = json.loads(text, object_pairs_hook=pairs_hook, parse_constant=_reject_constant,
                          parse_int=lambda s: Num(s, True), parse_float=lambda s: Num(s, False))
    except json.JSONDecodeError as error:
        raise JsonProblem("syntax", f"at character {error.pos}") from None
    except RecursionError:  # unreachable after the depth scan; kept so no input can crash the reader
        raise JsonProblem("depth") from None
    _check_strings(tree, reject_null, reject_nul)
    return tree


def _check_strings(tree, reject_null, reject_nul):
    stack = [tree]
    while stack:
        value = stack.pop()
        if isinstance(value, dict):
            for key, item in value.items():
                _check_text(key, reject_nul)
                stack.append(item)
        elif isinstance(value, list):
            stack.extend(value)
        elif isinstance(value, str):
            _check_text(value, reject_nul)
        elif value is None and reject_null:
            raise JsonProblem("null")


def _check_text(text, reject_nul):
    if _SURROGATE.search(text):
        raise JsonProblem("utf8", "lone surrogate escape")
    if reject_nul and "\x00" in text:
        raise JsonProblem("nul")


_INTEGER_TEXT = re.compile(r"-?(?:0|[1-9][0-9]*)")
_MAX_INTEGER_CHARS = len(str(-MAX_SAFE_INTEGER))  # 17


def safe_integer(num):
    """The int value of a Num that is an integer within +/-(2^53-1) spelled without '-0'; None otherwise."""
    text = num.text
    if not num.integral or len(text) > _MAX_INTEGER_CHARS or not _INTEGER_TEXT.fullmatch(text) or text == "-0":
        return None
    value = int(text)
    if not -MAX_SAFE_INTEGER <= value <= MAX_SAFE_INTEGER:
        return None
    return value


def integers_only(tree):
    """`tree` with every Num replaced by its int; raises ValueError at the first number that is not a safe integer."""
    def convert(value):
        if isinstance(value, Num):
            number = safe_integer(value)
            if number is None:
                raise ValueError("not a safe integer")
            return number
        return value

    root = [tree]
    stack = [(root, 0)]
    while stack:
        container, key = stack.pop()
        value = container[key]
        if isinstance(value, dict):
            for k in value:
                stack.append((value, k))
        elif isinstance(value, list):
            for i in range(len(value)):
                stack.append((value, i))
        else:
            container[key] = convert(value)
    return root[0]
