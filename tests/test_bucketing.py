"""Consistent bucketing: shared vectors, mmh3 reference, layer exclusivity, uniformity."""
import json
from pathlib import Path

import mmh3
from hypothesis import given, settings, strategies as st

from stats.distributions import chi2_sf
from trialrun_sdk.evaluate import BUCKETS, bucket, evaluate_flag
from trialrun_sdk.murmur3 import murmur3_32

VECTORS = json.loads((Path(__file__).parents[1] / "sdk" / "test_vectors.json").read_text())


def test_python_sdk_matches_all_10000_vectors():
    rows = VECTORS["buckets"]
    assert len(rows) == 10_000
    assert [bucket(s, u) for s, u, _ in rows] == [b for _, _, b in rows]


def test_python_sdk_matches_evaluation_vectors():
    cfg = VECTORS["evaluation_config"]
    for case in VECTORS["evaluation_cases"]:
        ev = evaluate_flag(cfg, case["flag"], case["ctx"])
        assert {"value": ev.value, "variant": ev.variant, "reason": ev.reason} == case["expected"]


@given(st.text(max_size=64), st.integers(min_value=0, max_value=2**32 - 1))
@settings(max_examples=3000)
def test_murmur_matches_reference_c_implementation(text, seed):
    assert murmur3_32(text, seed) == mmh3.hash(text.encode("utf-8"), seed, signed=False)


def _layer_config(ranges):
    flags = {}
    for i, (lo, hi) in enumerate(ranges):
        flags[f"f{i}"] = {"key": f"f{i}", "salt": f"fs{i}", "enabled": True, "defaultValue": "off",
                          "rules": [], "experiment": {
                              "key": f"e{i}", "salt": f"es{i}", "layer": {"key": "L", "salt": "layer-L"},
                              "ranges": [[lo, hi]],
                              "variants": [{"key": "control", "allocationBp": 5000, "value": "c"},
                                           {"key": "treatment", "allocationBp": 5000, "value": "t"}]}}
    return {"version": 1, "flags": flags}


@given(st.lists(st.integers(min_value=1, max_value=4000), min_size=2, max_size=5))
@settings(max_examples=60, deadline=None)
def test_experiments_in_one_layer_share_no_users(sizes):
    ranges, start = [], 0
    for size in sizes:
        if start + size > BUCKETS:
            break
        ranges.append((start, start + size - 1))
        start += size
    cfg = _layer_config(ranges)
    for u in range(3000):
        ctx = {"user_id": f"user-{u}"}
        memberships = sum(evaluate_flag(cfg, k, ctx).in_experiment for k in cfg["flags"])
        assert memberships <= 1


def test_buckets_and_variants_are_uniform():
    counts = [0] * 100
    for u in range(200_000):
        counts[bucket("layer-salt", f"u{u}") * 100 // BUCKETS] += 1
    exp = 200_000 / 100
    chi2 = sum((c - exp) ** 2 / exp for c in counts)
    assert chi2_sf(chi2, 99) > 0.001
    cfg = _layer_config([(0, 9999)])
    n = {"control": 0, "treatment": 0}
    for u in range(100_000):
        n[evaluate_flag(cfg, "f0", {"user_id": f"x{u}"}).variant] += 1
    chi2 = sum((v - 50_000) ** 2 / 50_000 for v in n.values())
    assert chi2_sf(chi2, 1) > 0.001


def test_ramping_up_keeps_existing_users():
    small = _layer_config([(0, 999)])
    large = _layer_config([(0, 4999)])
    for u in range(20_000):
        ctx = {"user_id": f"r{u}"}
        a = evaluate_flag(small, "f0", ctx)
        if a.in_experiment:
            b = evaluate_flag(large, "f0", ctx)
            assert b.in_experiment and b.variant == a.variant


def test_evaluation_order_killed_rules_experiment_default():
    cfg = _layer_config([(0, 9999)])
    f = cfg["flags"]["f0"]
    assert evaluate_flag(cfg, "f0", {"user_id": "a"}).reason == "experiment:e0"
    f["rules"] = [{"id": "vip", "conditions": {"attr": "plan", "op": "eq", "value": "vip"},
                   "serve": {"value": "vip"}}]
    assert evaluate_flag(cfg, "f0", {"user_id": "a", "plan": "vip"}).reason == "rule:vip"
    f["killed"] = True
    assert evaluate_flag(cfg, "f0", {"user_id": "a", "plan": "vip"}).reason == "killed"
    f["killed"] = False
    f["experiment"] = None
    assert evaluate_flag(cfg, "f0", {"user_id": "a"}).reason == "default"
