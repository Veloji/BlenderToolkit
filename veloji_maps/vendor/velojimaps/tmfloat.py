"""WGS 84 / UTM projection of many points in binary64, the same bits on every platform: forward for the GPX shaper's
points (design_trackA 6.4), inverse for the 2D preview's latitudes and longitudes (design 6.6).

utm.py projects one frame origin in decimal arithmetic at 60 digits, about a millisecond a point: too slow for the
200,000 points a GPX may hold. This module runs the same series (Krueger to sixth order in n, Karney 2011) in binary64,
with its own sine, cosine, arctangent, logarithm and hyperbolic functions, made only of +, -, *, /, math.sqrt,
math.frexp, math.ldexp and round(). Those are exact or correctly rounded on every platform Python runs on (binary64,
no fused multiply-add between Python operations, no extended precision), while math.sin, math.exp and the like come
from the platform's C library, whose last bit may differ between glibc and the Windows runtime. So the same latitude
and longitude give the same easting and northing bits on every machine and every Python version.

Accuracy: within a few nanometres of utm.project inside a zone and well beyond it (a test compares the two); the
shaper rounds to millimetres. Constants are computed once, in decimal arithmetic in this package's own context
(utm.decimal_context), and converted to binary64 by correct rounding.

Never complex numbers: CPython's complex multiply is one C expression, which a compiler may contract into a fused
multiply-add on some platforms.
"""

import math
from decimal import Decimal, localcontext
from fractions import Fraction

from velojimaps import utm

NANODEGREES = 10 ** 9


def _decimal_constants():
    with localcontext(utm.decimal_context()):
        pi = utm.pi()
        ln2 = Decimal(2).ln()
        f = utm._F                                              # the flattening utm.py uses, 28 digits (FROZEN there)
        n = f / (2 - f)
        n2, n3, n4, n5, n6 = n ** 2, n ** 3, n ** 4, n ** 5, n ** 6
        big_a = Decimal(6378137) / (1 + n) * (1 + n2 / 4 + n4 / 64 + n6 / 256)
        alpha = [
            n / 2 - 2 * n2 / 3 + 5 * n3 / 16 + 41 * n4 / 180 - 127 * n5 / 288 + 7891 * n6 / 37800,
            13 * n2 / 48 - 3 * n3 / 5 + 557 * n4 / 1440 + 281 * n5 / 630 - 1983433 * n6 / 1935360,
            61 * n3 / 240 - 103 * n4 / 140 + 15061 * n5 / 26880 + 167603 * n6 / 181440,
            49561 * n4 / 161280 - 179 * n5 / 168 + 6601661 * n6 / 7257600,
            34729 * n5 / 80640 - 3418889 * n6 / 1995840,
            212378941 * n6 / 319334400,
        ]
        # The inverse series (Karney 2011, eq. 36), for the 2D preview's latitudes and longitudes.
        beta = [
            n / 2 - 2 * n2 / 3 + 37 * n3 / 96 - n4 / 360 - 81 * n5 / 512 + 96199 * n6 / 604800,
            n2 / 48 + n3 / 15 - 437 * n4 / 1440 + 46 * n5 / 105 - 1118711 * n6 / 3870720,
            17 * n3 / 480 - 37 * n4 / 840 - 209 * n5 / 4480 + 5569 * n6 / 90720,
            4397 * n4 / 161280 - 11 * n5 / 504 - 830251 * n6 / 7257600,
            4583 * n5 / 161280 - 108847 * n6 / 3991680,
            20648693 * n6 / 638668800,
        ]
        e = 2 * n.sqrt() / (1 + n)
        return {"pi": pi, "ln2": ln2, "k0a": Decimal("0.9996") * big_a, "alpha": alpha, "beta": beta, "e": e,
                "e2m": 1 - e * e, "deg_per_rad": 180 / pi,
                "sqrt3": Decimal(3).sqrt(), "sqrt_half": Decimal("0.5").sqrt(),
                "tan_pi_12": 2 - Decimal(3).sqrt(), "rad_per_ndeg": pi / 180 / NANODEGREES}


def _split(value, bits):
    """(hi, lo): hi is value rounded down to `bits` significant bits (so small integers times hi are exact), lo the
    rest, both binary64."""
    x = float(value)
    m, e = math.frexp(x)
    hi = math.ldexp(math.floor(math.ldexp(m, bits)), e - bits)
    with localcontext(utm.decimal_context()):
        lo = float(value - Decimal(hi))
    return hi, lo


def _inverse_factorials(count):
    return [float(Fraction(1, math.factorial(k))) for k in range(count)]


_C = _decimal_constants()
_PI = float(_C["pi"])
_HALF_PI = float(_C["pi"] / 2)
_SIXTH_PI = float(_C["pi"] / 6)
_TWO_OVER_PI = float(2 / _C["pi"])
_PIO2_HI, _PIO2_LO = _split(_C["pi"] / 2, 33)
_LN2_HI, _LN2_LO = _split(_C["ln2"], 40)
_INV_LN2 = float(1 / _C["ln2"])
_SQRT3 = float(_C["sqrt3"])
_SQRT_HALF = float(_C["sqrt_half"])
_TAN_PI_12 = float(_C["tan_pi_12"])
_E = float(_C["e"])
_K0A = float(_C["k0a"])
_ALPHA = tuple(float(a) for a in _C["alpha"])
_BETA = tuple(float(b) for b in _C["beta"])
_E2M = float(_C["e2m"])
_NEWTON_STEPS = 5
DEGREES_PER_RADIAN = float(_C["deg_per_rad"])
RAD_PER_NANODEGREE = float(_C["rad_per_ndeg"])
_FALSE_EASTING = 500000.0
_FALSE_NORTHING_SOUTH = 10000000.0
_INV = _inverse_factorials(24)
_S3, _S5, _S7, _S9, _S11, _S13, _S15, _S17 = (_INV[k] if (k // 2) % 2 == 0 else -_INV[k]
                                               for k in (3, 5, 7, 9, 11, 13, 15, 17))
_C2, _C4, _C6, _C8, _C10, _C12, _C14, _C16, _C18 = (_INV[k] if (k // 2) % 2 == 0 else -_INV[k]
                                                     for k in (2, 4, 6, 8, 10, 12, 14, 16, 18))
_ODD = [0.0] + [float(Fraction(1, k)) for k in range(1, 32)]     # 1/k (index 0 unused)
# asinh(x) = sum (-1)^n (2n)! / (4^n (n!)^2 (2n+1)) x^(2n+1)
_ASINH = [float(Fraction((-1) ** k * math.factorial(2 * k), 4 ** k * math.factorial(k) ** 2 * (2 * k + 1)))
          for k in range(12)]


def sin_cos(x):
    """(sin x, cos x) for |x| up to a few thousand radians: reduction by pi/2 in two parts (Cody and Waite), then
    Taylor polynomials to x^17 and x^18 on [-pi/4, pi/4] (error below 1e-19)."""
    k = round(x * _TWO_OVER_PI)
    r = (x - k * _PIO2_HI) - k * _PIO2_LO
    z = r * r
    s = r + r * z * (_S3 + z * (_S5 + z * (_S7 + z * (_S9 + z * (_S11 + z * (_S13 + z * (_S15 + z * _S17)))))))
    c = 1.0 + z * (_C2 + z * (_C4 + z * (_C6 + z * (_C8 + z * (_C10 + z * (_C12 + z * (_C14 + z * (_C16
                                                                                              + z * _C18))))))))
    q = k & 3
    if q == 0:
        return s, c
    if q == 1:
        return c, -s
    if q == 2:
        return -s, -c
    return -c, s


def atan(x):
    """arctan x: atan(1/x) = pi/2 - atan(x) above 1, atan(x) = pi/6 + atan((x sqrt3 - 1) / (x + sqrt3)) above
    tan(pi/12), then the Taylor series to x^29 on |x| <= tan(pi/12) (error below 1e-18)."""
    negative = x < 0
    if negative:
        x = -x
    inverted = x > 1.0
    if inverted:
        x = 1.0 / x
    offset = 0.0
    if x > _TAN_PI_12:
        x = (x * _SQRT3 - 1.0) / (x + _SQRT3)
        offset = _SIXTH_PI
    result = offset + (x + x * _atan_tail(x * x))
    if inverted:
        result = _HALF_PI - result
    return -result if negative else result


def _atan_tail(z):
    """sum_{k=1..14} (-1)^k z^k / (2k+1), Horner from the highest term."""
    acc = 0.0
    for k in range(14, 0, -1):
        term = _ODD[2 * k + 1] if k % 2 == 0 else -_ODD[2 * k + 1]
        acc = z * (term + acc)
    return acc


def ln(x):
    """Natural logarithm of a positive finite x: x = m 2^e with m in [sqrt(1/2), sqrt 2), then
    ln m = 2 atanh((m - 1) / (m + 1)) by its series to s^23 (error below 1e-18)."""
    if not x > 0.0:
        raise ValueError("ln of a value that is not positive")
    m, e = math.frexp(x)
    if m < _SQRT_HALF:
        m *= 2.0
        e -= 1
    s = (m - 1.0) / (m + 1.0)
    z = s * s
    acc = 0.0
    for k in range(11, 0, -1):
        acc = z * (_ODD[2 * k + 1] + acc)
    p = 2.0 * (s + s * acc)
    return e * _LN2_HI + (e * _LN2_LO + p)


def exp(y):
    """e^y for |y| below about 700: y = k ln2 + r with |r| <= ln2 / 2, the Taylor series of e^r to r^16, then 2^k."""
    k = round(y * _INV_LN2)
    r = (y - k * _LN2_HI) - k * _LN2_LO
    acc = 0.0
    for j in range(16, 0, -1):
        acc = r * (_INV[j] + acc)
    return math.ldexp(1.0 + acc, k)


def sinh_cosh(y):
    """(sinh y, cosh y): Taylor series for |y| <= 0.5 (to y^19 and y^20), otherwise from exp."""
    if -0.5 <= y <= 0.5:
        z = y * y
        acc_s = 0.0
        for j in range(19, 1, -2):
            acc_s = z * (_INV[j] + acc_s)
        acc_c = 0.0
        for j in range(20, 0, -2):
            acc_c = z * (_INV[j] + acc_c)
        return y + y * acc_s, 1.0 + acc_c
    e = exp(y)
    inverse = 1.0 / e
    return (e - inverse) * 0.5, (e + inverse) * 0.5


def atanh_small(z):
    """atanh z for |z| <= 0.1 by its series to z^21 (error below 1e-22)."""
    if not -0.1 <= z <= 0.1:
        raise ValueError("atanh_small outside [-0.1, 0.1]")
    w = z * z
    acc = 0.0
    for k in range(10, 0, -1):
        acc = w * (_ODD[2 * k + 1] + acc)
    return z + z * acc


def asinh(x):
    """asinh x: its series to x^23 for |x| <= 0.1, otherwise ln(|x| + sqrt(x^2 + 1)) with the sign of x."""
    if -0.1 <= x <= 0.1:
        z = x * x
        acc = 0.0
        for k in range(11, 0, -1):
            acc = z * (_ASINH[k] + acc)
        return x + x * acc
    a = -x if x < 0 else x
    value = ln(a + math.sqrt(a * a + 1.0))
    return -value if x < 0 else value


class Projector:
    """The forward projection into one WGS 84 / UTM zone (EPSG 32601-32660 north, 32701-32760 south), with the zone's
    false easting and northing, in metres. Points may lie outside the zone, up to 10 degrees of longitude from its
    central meridian (the shaper keeps every route far inside that)."""

    MAX_DELTA_NANODEG = 10 * NANODEGREES

    def __init__(self, epsg):
        zone, north = utm.zone_of(epsg)
        self.epsg = epsg
        self.central_ndeg = (zone * 6 - 183) * NANODEGREES
        self.central_deg = float(zone * 6 - 183)
        self.false_northing = 0.0 if north else _FALSE_NORTHING_SOUTH

    def forward(self, lat_ndeg, lon_ndeg):
        """(easting, northing) in metres of a point given in whole nanodegrees."""
        delta = lon_ndeg - self.central_ndeg
        while delta > 180 * NANODEGREES:
            delta -= 360 * NANODEGREES
        while delta < -180 * NANODEGREES:
            delta += 360 * NANODEGREES
        if abs(delta) > self.MAX_DELTA_NANODEG or abs(lat_ndeg) > 89 * NANODEGREES:
            raise ValueError("the point is too far from the zone")
        phi = float(lat_ndeg) * RAD_PER_NANODEGREE
        lam = float(delta) * RAD_PER_NANODEGREE
        sin_phi, cos_phi = sin_cos(phi)
        tau = sin_phi / cos_phi
        sigma, _ = sinh_cosh(_E * atanh_small(_E * sin_phi))
        tau_p = tau * math.sqrt(1.0 + sigma * sigma) - sigma * math.sqrt(1.0 + tau * tau)
        sin_lam, cos_lam = sin_cos(lam)
        xi_p = atan(tau_p / cos_lam)
        eta_p = asinh(sin_lam / math.sqrt(tau_p * tau_p + cos_lam * cos_lam))
        s2, c2 = sin_cos(2.0 * xi_p)
        sh2, ch2 = sinh_cosh(2.0 * eta_p)
        sk, ck, shk, chk = s2, c2, sh2, ch2
        xi_sum = 0.0
        eta_sum = 0.0
        for a in _ALPHA:
            xi_sum += a * sk * chk
            eta_sum += a * ck * shk
            sk, ck = sk * c2 + ck * s2, ck * c2 - sk * s2
            shk, chk = shk * ch2 + chk * sh2, chk * ch2 + shk * sh2
        easting = _FALSE_EASTING + _K0A * (eta_p + eta_sum)
        northing = _K0A * (xi_p + xi_sum) + self.false_northing
        return easting, northing

    def inverse(self, easting, northing):
        """(latitude, longitude) in degrees of a point given in metres of this zone (the 2D preview's points, design
        6.6). Karney 2011: the inverse series with the beta coefficients, then Newton's method for tan(latitude)
        from the conformal tan, a fixed number of steps, with this module's functions only, so the bits are the
        same everywhere."""
        xi = (northing - self.false_northing) / _K0A
        eta = (easting - _FALSE_EASTING) / _K0A
        s2, c2 = sin_cos(2.0 * xi)
        sh2, ch2 = sinh_cosh(2.0 * eta)
        sk, ck, shk, chk = s2, c2, sh2, ch2
        xi_sum = 0.0
        eta_sum = 0.0
        for b in _BETA:
            xi_sum += b * sk * chk
            eta_sum += b * ck * shk
            sk, ck = sk * c2 + ck * s2, ck * c2 - sk * s2
            shk, chk = shk * ch2 + chk * sh2, chk * ch2 + shk * sh2
        xi_p = xi - xi_sum
        eta_p = eta - eta_sum
        sin_xi, cos_xi = sin_cos(xi_p)
        sinh_eta, _ = sinh_cosh(eta_p)
        tau_p = sin_xi / math.sqrt(sinh_eta * sinh_eta + cos_xi * cos_xi)
        lam = atan(sinh_eta / cos_xi)
        tau = tau_p / _E2M
        for _ in range(_NEWTON_STEPS):
            tau1 = math.sqrt(1.0 + tau * tau)
            sigma, _ = sinh_cosh(_E * atanh_small(_E * tau / tau1))
            tau_pa = tau * math.sqrt(1.0 + sigma * sigma) - sigma * tau1
            tau += ((tau_p - tau_pa) / math.sqrt(1.0 + tau_pa * tau_pa)
                    * (1.0 + _E2M * tau * tau) / (_E2M * tau1))
        return atan(tau) * DEGREES_PER_RADIAN, self.central_deg + lam * DEGREES_PER_RADIAN
