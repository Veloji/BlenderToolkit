"""WGS 84 / UTM forward projection of a frame origin (DOORS.md D9), in decimal arithmetic.

The compiler projects the source's origin (latitude and longitude in nanodegrees) to the UTM easting and northing of
the frame's zone, in whole millimetres (the frame's normative values). It uses Krueger's series to sixth order in n
(Karney 2011, "Transverse Mercator with an accuracy of a few nanometers"), accurate to well under a millimetre within
the zone and far beyond it.

Everything is computed with Python's decimal module at 60 significant digits, with this file's own series for sin, cos
and atan and decimal's correctly rounded exp, ln and sqrt. So the result does not depend on the platform's C maths
library (glibc and the Windows CRT may differ in the last bit of sin or atan), and the same input gives the same
millimetres on every machine. Rounding to millimetres is half-even.

Every computation runs in a fresh context of this package (decimal_context), never the caller's: a process that embeds
the compiler may have changed its own context's precision, rounding or traps.
"""

from decimal import (ROUND_HALF_EVEN, Context, Decimal, DivisionByZero, InvalidOperation, Overflow, localcontext)

PRECISION = 60


def decimal_context(precision=PRECISION):
    """A fresh context: half-even, Python's default exponent limits and traps, no flags set."""
    return Context(prec=precision, rounding=ROUND_HALF_EVEN, Emin=-999999, Emax=999999, capitals=1, clamp=0, flags=[],
                   traps=[InvalidOperation, DivisionByZero, Overflow])


_PI = Decimal("3.14159265358979323846264338327950288419716939937510582097494459230781640628620899863")
_A = Decimal(6378137)
# The flattening at 28 digits: the value this module has always used (it was computed at import in Python's default
# context). FROZEN: a more precise value could move a projected origin across a millimetre.
_F = decimal_context(28).divide(Decimal(1), Decimal("298.257223563"))
_K0 = Decimal("0.9996")
_FALSE_EASTING = Decimal(500000)
_FALSE_NORTHING_SOUTH = Decimal(10000000)


class ProjectionError(ValueError):
    """An origin that cannot be projected in the given zone (more than 80 degrees of longitude away)."""


def zone_of(epsg):
    """(zone number, northern hemisphere) for a WGS 84 / UTM EPSG code, or ValueError."""
    if 32601 <= epsg <= 32660:
        return epsg - 32600, True
    if 32701 <= epsg <= 32760:
        return epsg - 32700, False
    raise ValueError("not a WGS 84 / UTM zone")


def _eps():
    return Decimal(10) ** -(PRECISION + 5)


def _sin(x):
    term, total, k = x, x, 1
    x2 = x * x
    while abs(term) > _eps():
        term = -term * x2 / ((2 * k) * (2 * k + 1))
        total += term
        k += 1
    return total


def _cos(x):
    term, total, k = Decimal(1), Decimal(1), 1
    x2 = x * x
    while abs(term) > _eps():
        term = -term * x2 / ((2 * k - 1) * (2 * k))
        total += term
        k += 1
    return total


def _atan(x):
    if x < 0:
        return -_atan(-x)
    if x > 1:
        return _PI / 2 - _atan(1 / x)
    # Halve the angle twice: atan(x) = 2 atan(x / (1 + sqrt(1 + x^2))), then the Taylor series converges fast.
    for _ in range(2):
        x = x / (1 + (1 + x * x).sqrt())
    term, total, k = x, x, 1
    x2 = x * x
    while abs(term) > _eps():
        term = -term * x2
        total += term / (2 * k + 1)
        k += 1
        if k > 10_000:
            break
    return total * 4


def _atanh(x):
    return ((1 + x) / (1 - x)).ln() / 2


def _sinh(x):
    e = x.exp()
    return (e - 1 / e) / 2


def _cosh(x):
    e = x.exp()
    return (e + 1 / e) / 2


def project(lat_nanodeg, lon_nanodeg, epsg):
    """(easting_mm, northing_mm) of a point in the zone `epsg`, rounded half-even to whole millimetres."""
    zone, north = zone_of(epsg)
    with localcontext(decimal_context(PRECISION)):
        lat_deg = Decimal(lat_nanodeg) / Decimal(10 ** 9)
        lon_deg = Decimal(lon_nanodeg) / Decimal(10 ** 9)
        central = Decimal(zone * 6 - 183)
        delta_deg = lon_deg - central
        while delta_deg > 180:
            delta_deg -= 360
        while delta_deg < -180:
            delta_deg += 360
        if abs(delta_deg) >= 80 or abs(lat_deg) >= 90:
            raise ProjectionError("origin too far from the zone")
        phi = lat_deg * _PI / 180
        lam = delta_deg * _PI / 180

        n = _F / (2 - _F)
        n2, n3, n4, n5, n6 = n ** 2, n ** 3, n ** 4, n ** 5, n ** 6
        big_a = _A / (1 + n) * (1 + n2 / 4 + n4 / 64 + n6 / 256)
        alpha = [
            n / 2 - 2 * n2 / 3 + 5 * n3 / 16 + 41 * n4 / 180 - 127 * n5 / 288 + 7891 * n6 / 37800,
            13 * n2 / 48 - 3 * n3 / 5 + 557 * n4 / 1440 + 281 * n5 / 630 - 1983433 * n6 / 1935360,
            61 * n3 / 240 - 103 * n4 / 140 + 15061 * n5 / 26880 + 167603 * n6 / 181440,
            49561 * n4 / 161280 - 179 * n5 / 168 + 6601661 * n6 / 7257600,
            34729 * n5 / 80640 - 3418889 * n6 / 1995840,
            212378941 * n6 / 319334400,
        ]
        e = 2 * n.sqrt() / (1 + n)                          # first eccentricity
        sin_phi = _sin(phi)
        t = _sinh(_atanh(sin_phi) - e * _atanh(e * sin_phi))
        cos_lam = _cos(lam)
        xi_p = _atan(t / cos_lam)
        eta_p = _atanh(_sin(lam) / (1 + t * t).sqrt())
        xi, eta = xi_p, eta_p
        for j, a_j in enumerate(alpha, start=1):
            two_j_xi = 2 * j * xi_p
            two_j_eta = 2 * j * eta_p
            xi += a_j * _sin(two_j_xi) * _cosh(two_j_eta)
            eta += a_j * _cos(two_j_xi) * _sinh(two_j_eta)
        easting = _FALSE_EASTING + _K0 * big_a * eta
        northing = _K0 * big_a * xi + (0 if north else _FALSE_NORTHING_SOUTH)
        to_mm = Decimal(1000)
        return (int((easting * to_mm).to_integral_value(rounding=ROUND_HALF_EVEN)),
                int((northing * to_mm).to_integral_value(rounding=ROUND_HALF_EVEN)))


def sin_cos(numerator, denominator):
    """(sin, cos) of 2*pi*numerator/denominator as Decimals at 60 digits: platform-independent trigonometry for the
    fixture generator's shapes."""
    with localcontext(decimal_context(PRECISION)):
        angle = 2 * _PI * Decimal(numerator) / Decimal(denominator)
        while angle > _PI:
            angle -= 2 * _PI
        while angle < -_PI:
            angle += 2 * _PI
        return _sin(angle), _cos(angle)


def sin_cos_angle(angle):
    """(sin, cos) of a Decimal angle in radians, at 60 digits."""
    with localcontext(decimal_context(PRECISION)):
        while angle > _PI:
            angle -= 2 * _PI
        while angle < -_PI:
            angle += 2 * _PI
        return _sin(angle), _cos(angle)


def arcsin(x):
    """asin of a Decimal in [-1, 1], at 60 digits."""
    with localcontext(decimal_context(PRECISION)):
        if abs(x) == 1:
            return _PI / 2 if x > 0 else -_PI / 2
        return _atan(x / (1 - x * x).sqrt())


def pi():
    return +_PI


def to_mm(metres):
    """A Decimal number of metres rounded half-even to whole millimetres."""
    with localcontext(decimal_context(PRECISION)):
        return int((metres * 1000).to_integral_value(rounding=ROUND_HALF_EVEN))


def in_zone(lon_nanodeg, epsg):
    """Whether a longitude lies within its zone's 6 degrees (the compiler only warns when it does not)."""
    zone, _ = zone_of(epsg)
    west = (zone * 6 - 186) * 10 ** 9
    return west <= lon_nanodeg <= west + 6 * 10 ** 9
