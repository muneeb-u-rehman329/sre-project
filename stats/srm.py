"""Sample ratio mismatch (SRM) detection.

A chi-squared goodness-of-fit test of observed unique exposed users per
variant against the configured allocation:

    chi2 = sum_i (O_i - E_i)^2 / E_i,   E_i = N p_i,   df = k - 1

A p-value below 0.001 marks the experiment SRM DETECTED. The low threshold
keeps false alarms rare when many experiments are checked every 5 minutes.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Mapping

from .distributions import chi2_sf

SRM_THRESHOLD = 0.001


@dataclass
class SrmResult:
    chi2: float
    df: int
    p_value: float
    ok: bool
    threshold: float
    observed: dict[str, int]
    expected: dict[str, float]
    total: int

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class SegmentFinding:
    dimension: str
    value: str
    p_value: float
    total: int
    observed: dict[str, int] = field(default_factory=dict)
    expected_share: dict[str, float] = field(default_factory=dict)
    observed_share: dict[str, float] = field(default_factory=dict)


def srm_check(observed: Mapping[str, int], allocation_bp: Mapping[str, int],
              threshold: float = SRM_THRESHOLD) -> SrmResult:
    """Test observed counts against allocations given in basis points."""
    keys = list(allocation_bp)
    total_bp = sum(allocation_bp.values())
    n = sum(int(observed.get(k, 0)) for k in keys)
    obs = {k: int(observed.get(k, 0)) for k in keys}
    expected = {k: n * allocation_bp[k] / total_bp if total_bp else 0.0 for k in keys}
    if n == 0:
        return SrmResult(0.0, max(len(keys) - 1, 0), 1.0, True, threshold, obs, expected, 0)
    chi2 = 0.0
    impossible = False
    active = 0
    for k in keys:
        e = expected[k]
        if e == 0:
            if obs[k] > 0:
                impossible = True  # users in an arm that should be empty
            continue
        active += 1
        chi2 += (obs[k] - e) ** 2 / e
    df = max(active - 1, 0)
    if impossible:
        p = 0.0
    elif df == 0:
        p = 1.0
    else:
        p = chi2_sf(chi2, df)
    return SrmResult(chi2, df, p, p >= threshold, threshold, obs, expected, n)


def srm_breakdown(segments: Mapping[tuple[str, str], Mapping[str, int]],
                  allocation_bp: Mapping[str, int], min_users: int = 200,
                  limit: int = 10) -> list[SegmentFinding]:
    """Rank segments (e.g. ("sdk_version", "2.3.1")) by how strongly they mismatch.

    The segment with the smallest p-value is the diagnosis hint shown to the
    owner: it tells them where users went missing.
    """
    total_bp = sum(allocation_bp.values()) or 1
    findings: list[SegmentFinding] = []
    for (dim, value), counts in segments.items():
        res = srm_check(counts, allocation_bp)
        if res.total < min_users:
            continue
        findings.append(SegmentFinding(
            dimension=dim, value=value, p_value=res.p_value, total=res.total,
            observed=res.observed,
            expected_share={k: allocation_bp[k] / total_bp for k in allocation_bp},
            observed_share={k: (res.observed[k] / res.total if res.total else 0.0)
                            for k in res.observed},
        ))
    findings.sort(key=lambda f: f.p_value)
    return findings[:limit]
