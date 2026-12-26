"""Bucket ranges inside a layer. Each experiment owns a contiguous, non-overlapping
range, so a user's layer bucket falls in at most one experiment of the layer."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..common.models import Experiment, LayerAllocation

HOLDING_STATUSES = ("DRAFT", "RUNNING", "PAUSED")


def taken_ranges(s: Session, layer_id: int, exclude_experiment: int | None = None) -> list[tuple[int, int]]:
    rows = s.execute(select(LayerAllocation.bucket_from, LayerAllocation.bucket_to, LayerAllocation.experiment_id)
                     .join(Experiment, Experiment.id == LayerAllocation.experiment_id)
                     .where(LayerAllocation.layer_id == layer_id, LayerAllocation.active.is_(True),
                            Experiment.status.in_(HOLDING_STATUSES))).all()
    return sorted((a, b) for a, b, e in rows if e != exclude_experiment)


def find_range(taken: list[tuple[int, int]], size: int, buckets: int = 10_000) -> tuple[int, int] | None:
    """First-fit search for ``size`` free contiguous buckets."""
    if size <= 0 or size > buckets:
        return None
    cursor = 0
    for lo, hi in sorted(taken):
        if lo - cursor >= size:
            return cursor, cursor + size - 1
        cursor = max(cursor, hi + 1)
    if buckets - cursor >= size:
        return cursor, cursor + size - 1
    return None


def overlaps(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] <= b[1] and b[0] <= a[1]


def extend_range(taken: list[tuple[int, int]], current: tuple[int, int], new_size: int,
                 buckets: int = 10_000) -> tuple[int, int] | None:
    """Ramp traffic up by widening the range at its upper edge, so users already
    in the experiment stay in. Shrinking cuts the upper edge."""
    lo, _ = current
    hi = lo + new_size - 1
    if new_size <= 0 or hi >= buckets:
        return None
    if any(overlaps((lo, hi), t) for t in taken):
        return None
    return lo, hi
