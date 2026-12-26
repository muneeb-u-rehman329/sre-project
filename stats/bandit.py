"""Thompson-sampling multi-armed bandit (design doc section 8.3).

Each arm has a Beta(successes + 1, failures + 1) posterior. Every update we
draw ``draws`` samples per arm, count how often each arm has the highest
sample, and use those win shares as the new allocation, with a floor (5% by
default) so every arm keeps learning.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

import numpy as np


def win_probabilities(successes: Sequence[int], trials: Sequence[int], draws: int = 10_000,
                      rng: np.random.Generator | None = None) -> np.ndarray:
    rng = rng or np.random.default_rng()
    s = np.asarray(successes, dtype=float)
    n = np.asarray(trials, dtype=float)
    samples = rng.beta(s + 1.0, n - s + 1.0, size=(draws, s.size))
    winners = samples.argmax(axis=1)
    return np.bincount(winners, minlength=s.size) / draws


def apply_floor(shares: Sequence[float], floor: float) -> np.ndarray:
    """Raise every share to at least ``floor``, scaling the others down proportionally."""
    w = np.asarray(shares, dtype=float)
    k = w.size
    if floor * k > 1.0:
        raise ValueError("floor too large for the number of arms")
    w = w / w.sum() if w.sum() > 0 else np.full(k, 1.0 / k)
    fixed = np.zeros(k, dtype=bool)
    for _ in range(k):
        low = (w < floor) & ~fixed
        if not low.any():
            break
        fixed |= low
        free = ~fixed
        remaining = 1.0 - floor * fixed.sum()
        w[fixed] = floor
        free_total = w[free].sum()
        if free_total > 0:
            w[free] = w[free] / free_total * remaining
        else:
            w[free] = remaining / max(free.sum(), 1)
    return w


def to_basis_points(weights: Sequence[float], total: int = 10_000) -> list[int]:
    """Integer allocations summing exactly to ``total`` (largest remainder)."""
    w = np.asarray(weights, dtype=float)
    raw = w / w.sum() * total
    base = np.floor(raw).astype(int)
    short = total - int(base.sum())
    order = np.argsort(-(raw - base), kind="stable")
    for i in order[:short]:
        base[i] += 1
    return [int(x) for x in base]


def thompson_allocation(successes: Sequence[int], trials: Sequence[int], floor: float = 0.05,
                        draws: int = 10_000, rng: np.random.Generator | None = None) -> np.ndarray:
    return apply_floor(win_probabilities(successes, trials, draws, rng), floor)


@dataclass
class BanditSimulation:
    policy: str
    rates: list[float]
    users: int
    conversions: int
    expected_regret: float
    pulls: list[int]
    best_arm_share: list[tuple[int, float]] = field(default_factory=list)  # (users so far, share)
    allocations: list[tuple[int, list[float]]] = field(default_factory=list)


def simulate(rates: Sequence[float], users: int = 100_000, policy: str = "thompson",
             update_every: int = 1_000, floor: float = 0.05, draws: int = 10_000,
             seed: int = 7) -> BanditSimulation:
    """Simulate a fixed equal split or Thompson sampling with batched updates.

    ``update_every`` users correspond to one 5-minute update interval.
    """
    rng = np.random.default_rng(seed)
    rates = list(rates)
    k = len(rates)
    best = int(np.argmax(rates))
    succ = np.zeros(k, dtype=int)
    pulls = np.zeros(k, dtype=int)
    weights = np.full(k, 1.0 / k)
    regret = 0.0
    share_track: list[tuple[int, float]] = []
    alloc_track: list[tuple[int, list[float]]] = [(0, weights.tolist())]
    served = 0
    while served < users:
        batch = min(update_every, users - served)
        arms = rng.choice(k, size=batch, p=weights)
        counts = np.bincount(arms, minlength=k)
        conv = rng.binomial(counts, rates)
        succ += conv
        pulls += counts
        regret += float(sum(counts[i] * (rates[best] - rates[i]) for i in range(k)))
        served += batch
        share_track.append((served, float(counts[best] / batch)))
        if policy == "thompson":
            weights = thompson_allocation(succ, pulls, floor=floor, draws=draws, rng=rng)
            alloc_track.append((served, weights.tolist()))
    return BanditSimulation(policy, rates, users, int(succ.sum()), regret, pulls.tolist(),
                            share_track, alloc_track)
