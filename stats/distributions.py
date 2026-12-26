"""Probability distributions implemented from first principles.

Only the standard-library ``math`` module is used (log-gamma, erf/erfc, exp,
log). SciPy is never imported by product code; the test-suite uses it to
cross-check every function here on thousands of random inputs.

Implemented:
    * normal pdf / cdf / sf / ppf  (ppf: Acklam's approximation + Halley steps)
    * regularised incomplete beta  I_x(a, b)  (Lentz continued fraction)
    * Student-t pdf / cdf / sf / two-sided p / ppf
    * regularised upper incomplete gamma Q(a, x)  (series + continued fraction)
    * chi-squared cdf / sf
"""

from __future__ import annotations

import math

_EPS = 1e-16
_FPMIN = 1e-300
_MAXIT = 1_000_000
_SQRT2 = math.sqrt(2.0)
_SQRT2PI = math.sqrt(2.0 * math.pi)


# --------------------------------------------------------------------------
# Normal distribution
# --------------------------------------------------------------------------
def norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / _SQRT2PI


def norm_cdf(x: float) -> float:
    return 0.5 * math.erfc(-x / _SQRT2)


def norm_sf(x: float) -> float:
    return 0.5 * math.erfc(x / _SQRT2)


# Coefficients of Peter Acklam's rational approximation of the normal quantile.
_A = (-3.969683028665376e01, 2.209460984245205e02, -2.759285104469687e02,
      1.383577518672690e02, -3.066479806614716e01, 2.506628277459239e00)
_B = (-5.447609879822406e01, 1.615858368580409e02, -1.556989798598866e02,
      6.680131188771972e01, -1.328068155288572e01)
_C = (-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e00,
      -2.549732539343734e00, 4.374664141464968e00, 2.938163982698783e00)
_D = (7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e00,
      3.754408661907416e00)


def norm_ppf(p: float) -> float:
    """Inverse of the standard normal CDF."""
    if math.isnan(p) or p < 0.0 or p > 1.0:
        raise ValueError(f"probability out of range: {p}")
    if p == 0.0:
        return -math.inf
    if p == 1.0:
        return math.inf
    if p > 0.5:
        return -norm_ppf(1.0 - p)
    if p < 0.02425:
        q = math.sqrt(-2.0 * math.log(p))
        x = ((((((_C[0] * q + _C[1]) * q + _C[2]) * q + _C[3]) * q + _C[4]) * q + _C[5])
             / ((((_D[0] * q + _D[1]) * q + _D[2]) * q + _D[3]) * q + 1.0))
    else:
        q = p - 0.5
        r = q * q
        x = ((((((_A[0] * r + _A[1]) * r + _A[2]) * r + _A[3]) * r + _A[4]) * r + _A[5]) * q
             / (((((_B[0] * r + _B[1]) * r + _B[2]) * r + _B[3]) * r + _B[4]) * r + 1.0))
    # Two Halley refinement steps bring the result to full double precision.
    for _ in range(2):
        e = norm_cdf(x) - p
        u = e * _SQRT2PI * math.exp(0.5 * x * x)
        x = x - u / (1.0 + 0.5 * x * u)
    return x


# --------------------------------------------------------------------------
# Regularised incomplete beta function
# --------------------------------------------------------------------------
def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction for I_x(a, b), evaluated with the modified Lentz method."""
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < _FPMIN:
        d = _FPMIN
    d = 1.0 / d
    h = d
    for m in range(1, _MAXIT + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < _FPMIN:
            d = _FPMIN
        c = 1.0 + aa / c
        if abs(c) < _FPMIN:
            c = _FPMIN
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < _FPMIN:
            d = _FPMIN
        c = 1.0 + aa / c
        if abs(c) < _FPMIN:
            c = _FPMIN
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < _EPS:
            return h
    raise ArithmeticError(f"betacf did not converge (a={a}, b={b}, x={x})")


def betainc(a: float, b: float, x: float, y: float | None = None) -> float:
    """Regularised incomplete beta function I_x(a, b).

    ``y`` may be passed as an exactly computed ``1 - x``; this avoids
    cancellation when x is very close to 1 (e.g. a t statistic near zero).
    """
    if a <= 0 or b <= 0:
        raise ValueError("a and b must be positive")
    if y is None:
        y = 1.0 - x
    if x <= 0.0:
        return 0.0
    if y <= 0.0:
        return 1.0
    ln_front = (math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
                + a * math.log(x) + b * math.log(y))
    if x < (a + 1.0) / (a + b + 2.0):
        return math.exp(ln_front) * _betacf(a, b, x) / a
    return 1.0 - math.exp(ln_front) * _betacf(b, a, y) / b


# --------------------------------------------------------------------------
# Student's t distribution
# --------------------------------------------------------------------------
def t_pdf(t: float, df: float) -> float:
    if math.isinf(df):
        return norm_pdf(t)
    ln = (math.lgamma((df + 1.0) / 2.0) - math.lgamma(df / 2.0)
          - 0.5 * math.log(df * math.pi) - (df + 1.0) / 2.0 * math.log1p(t * t / df))
    return math.exp(ln)


def _t_tail_both(t: float, df: float) -> float:
    """P(|T| > |t|)."""
    t2 = t * t
    denom = df + t2
    return betainc(df / 2.0, 0.5, df / denom, t2 / denom)


def t_sf(t: float, df: float) -> float:
    """P(T > t)."""
    if df <= 0:
        raise ValueError("df must be positive")
    if math.isinf(df):
        return norm_sf(t)
    if math.isinf(t):
        return 0.0 if t > 0 else 1.0
    half = 0.5 * _t_tail_both(t, df)
    return half if t > 0 else 1.0 - half


def t_cdf(t: float, df: float) -> float:
    """P(T <= t)."""
    return t_sf(-t, df)


def t_two_sided_p(t: float, df: float) -> float:
    if math.isinf(df):
        return min(1.0, 2.0 * norm_sf(abs(t)))
    if math.isinf(t):
        return 0.0
    return min(1.0, _t_tail_both(t, df))


def t_ppf(p: float, df: float) -> float:
    """Quantile of Student's t, by safeguarded Newton iteration on t_cdf."""
    if not 0.0 <= p <= 1.0:
        raise ValueError(f"probability out of range: {p}")
    if p == 0.0:
        return -math.inf
    if p == 1.0:
        return math.inf
    if math.isinf(df):
        return norm_ppf(p)
    if p == 0.5:
        return 0.0
    if p > 0.5:
        return -t_ppf(1.0 - p, df)
    # Lower tail: the answer is negative. Start from a Cornish-Fisher guess.
    z = norm_ppf(p)
    x = z + (z ** 3 + z) / (4.0 * df) + (5 * z ** 5 + 16 * z ** 3 + 3 * z) / (96.0 * df * df)
    hi = 0.0
    lo = min(x, -1.0)
    while t_cdf(lo, df) > p:
        lo *= 2.0
        if lo < -1e300:
            return -math.inf
    x = min(max(x, lo), hi)
    for _ in range(200):
        f = t_cdf(x, df) - p
        if f > 0:
            hi = x
        else:
            lo = x
        dens = t_pdf(x, df)
        new = x - f / dens if dens > 0 else 0.5 * (lo + hi)
        if not lo < new < hi:
            new = 0.5 * (lo + hi)
        if abs(new - x) <= 1e-14 * max(1.0, abs(x)):
            return new
        x = new
    return x


# --------------------------------------------------------------------------
# Incomplete gamma and chi-squared
# --------------------------------------------------------------------------
def _gamma_series(a: float, x: float) -> float:
    """Lower regularised incomplete gamma P(a, x) by its power series."""
    ap = a
    total = 1.0 / a
    delta = total
    for _ in range(_MAXIT):
        ap += 1.0
        delta *= x / ap
        total += delta
        if abs(delta) < abs(total) * _EPS:
            return total * math.exp(-x + a * math.log(x) - math.lgamma(a))
    raise ArithmeticError("gamma series did not converge")


def _gamma_cf(a: float, x: float) -> float:
    """Upper regularised incomplete gamma Q(a, x) by continued fraction (Lentz)."""
    b = x + 1.0 - a
    c = 1.0 / _FPMIN
    d = 1.0 / b
    h = d
    for i in range(1, _MAXIT):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        if abs(d) < _FPMIN:
            d = _FPMIN
        c = b + an / c
        if abs(c) < _FPMIN:
            c = _FPMIN
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < _EPS:
            return math.exp(-x + a * math.log(x) - math.lgamma(a)) * h
    raise ArithmeticError("gamma continued fraction did not converge")


def gammainc_upper(a: float, x: float) -> float:
    """Regularised upper incomplete gamma function Q(a, x)."""
    if a <= 0:
        raise ValueError("a must be positive")
    if x <= 0.0:
        return 1.0
    if math.isinf(x):
        return 0.0
    if x < a + 1.0:
        return 1.0 - _gamma_series(a, x)
    return _gamma_cf(a, x)


def chi2_sf(x: float, k: float) -> float:
    """P(X > x) for X ~ chi-squared with k degrees of freedom."""
    return gammainc_upper(k / 2.0, x / 2.0)


def chi2_cdf(x: float, k: float) -> float:
    return 1.0 - chi2_sf(x, k)
