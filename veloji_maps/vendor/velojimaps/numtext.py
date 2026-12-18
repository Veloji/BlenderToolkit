"""Exact conversion of JSON number text to whole units (metres to mm, degrees to nanodegrees, ...).

Source numbers are never turned into floats: map.source.schema.json limits decimals on the JSON text (x-maxDecimals),
so "3.6" metres is exactly 3600 mm and "50.1234" is refused before any rounding could hide it.
"""

import re

from velojimaps.canonjson import Num

_NUMBER = re.compile(r"(-?)(0|[1-9][0-9]*)(?:\.([0-9]+))?(?:[eE]([+-]?[0-9]+))?")
_MAX_TEXT = 40          # longer number text is out of every range this format has
_MAX_EXPONENT = 40


class NotANumber(ValueError):
    pass


class TooManyDecimals(ValueError):
    pass


class OutOfRange(ValueError):
    pass


def decimals_of(num):
    """How many decimal places the text spells (with an exponent, after applying it); 0 for integers."""
    match = _parse(num)
    fraction = match.group(3) or ""
    exponent = int(match.group(4) or "0")
    return max(0, len(fraction) - exponent)


def _parse(num):
    if not isinstance(num, Num):
        raise NotANumber("not a number")
    if len(num.text) > _MAX_TEXT:
        raise OutOfRange("number text too long")
    match = _NUMBER.fullmatch(num.text)
    if match is None:
        raise NotANumber("not a JSON number")
    if abs(int(match.group(4) or "0")) > _MAX_EXPONENT:
        raise OutOfRange("exponent")
    return match


def scaled(num, decimals):
    """The number times 10**decimals as an exact int; TooManyDecimals when the text has more decimal places."""
    match = _parse(num)
    sign, whole, fraction, exponent = match.group(1), match.group(2), match.group(3) or "", int(match.group(4) or "0")
    if max(0, len(fraction) - exponent) > decimals:
        raise TooManyDecimals("too many decimal places")
    digits = int(whole + fraction)
    shift = decimals - len(fraction) + exponent
    value = digits * 10 ** shift if shift >= 0 else digits // 10 ** (-shift)
    return -value if sign else value


def to_text(value, decimals):
    """An exact decimal text for value / 10**decimals, with no trailing zeros ("3600", 3 -> "3.6")."""
    sign = "-" if value < 0 else ""
    value = abs(value)
    whole, fraction = divmod(value, 10 ** decimals)
    if fraction == 0:
        return f"{sign}{whole}"
    text = str(fraction).rjust(decimals, "0").rstrip("0")
    return f"{sign}{whole}.{text}"
