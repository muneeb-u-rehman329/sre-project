"""Multiple-testing corrections returning adjusted p-values.

* Holm-Bonferroni (step-down) controls the family-wise error rate: the chance
  of any false positive among the secondary metrics.
* Benjamini-Hochberg (step-up) controls the false discovery rate; offered for
  exploratory dashboards with many metrics.

Adjusted p-values are returned in the input order, so ``adj[i] < alpha`` is the
decision for hypothesis i.
"""

from __future__ import annotations

from typing import Sequence


def holm(pvalues: Sequence[float]) -> list[float]:
    m = len(pvalues)
    order = sorted(range(m), key=lambda i: pvalues[i])
    adjusted = [0.0] * m
    running = 0.0
    for rank, idx in enumerate(order):
        value = min(1.0, (m - rank) * pvalues[idx])
        running = max(running, value)
        adjusted[idx] = running
    return adjusted


def benjamini_hochberg(pvalues: Sequence[float]) -> list[float]:
    m = len(pvalues)
    order = sorted(range(m), key=lambda i: pvalues[i])
    adjusted = [0.0] * m
    running = 1.0
    for rank in range(m - 1, -1, -1):
        idx = order[rank]
        value = min(1.0, pvalues[idx] * m / (rank + 1))
        running = min(running, value)
        adjusted[idx] = running
    return adjusted


def adjust(pvalues: Sequence[float], method: str) -> list[float]:
    method = method.lower()
    if method in ("holm", "holm-bonferroni"):
        return holm(pvalues)
    if method in ("bh", "fdr", "benjamini-hochberg"):
        return benjamini_hochberg(pvalues)
    if method in ("none", ""):
        return list(pvalues)
    raise ValueError(f"unknown correction method: {method}")
