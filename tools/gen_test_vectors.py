"""Generate sdk/test_vectors.json and sdk/signing_fixture.json (run once, then commit).

* 10,000 (salt, user, expected bucket) rows covering every MurmurHash tail
  length, unicode and empty strings.
* Raw murmur3 known-answer values, cross-checked against the reference C
  implementation (the ``mmh3`` package) when it is installed.
* ~2,000 full evaluation cases (config + context -> value, variant, reason).
* A signing fixture: public key, a valid envelope, a one-byte-tampered one and
  an older-version one, so both SDKs prove they reject bad configs.

Usage:  python tools/gen_test_vectors.py
"""

from __future__ import annotations

import base64
import hashlib
import json
import random
import string
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "sdk" / "python"))

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

from trialrun_sdk.evaluate import bucket, evaluate_flag  # noqa: E402
from trialrun_sdk.murmur3 import murmur3_32  # noqa: E402
from trialrun_sdk.signing import canonical_json  # noqa: E402

ALPHABET = string.ascii_letters + string.digits + "-_:.@"
UNICODE = ["ü", "名前", "ñ", "😀", "ß", "Ω", "é", "中文用户", "👩‍💻"]


def rand_text(rng: random.Random, lo: int, hi: int) -> str:
    n = rng.randint(lo, hi)
    s = "".join(rng.choice(ALPHABET) for _ in range(n))
    if rng.random() < 0.1:
        pos = rng.randint(0, len(s))
        s = s[:pos] + rng.choice(UNICODE) + s[pos:]
    return s


EVAL_CONFIG = {
    "schema": 1, "environment": "test", "orgId": 1, "version": 42, "issuedAt": "2026-12-13T00:00:00Z",
    "flags": {
        "checkout": {
            "key": "checkout", "salt": "flag-checkout-7f3a", "enabled": True, "killed": False,
            "defaultValue": "control",
            "rules": [
                {"id": "r1", "conditions": {"all": [
                    {"attr": "country", "op": "eq", "value": "PK"},
                    {"attr": "plan", "op": "in", "value": ["pro", "team"]}]},
                 "serve": {"value": "pk-pro"}},
                {"id": "r2", "conditions": {"attr": "age", "op": "gt", "value": 30},
                 "serve": {"rollout": {"bp": 2500, "value": "older"}}},
                {"id": "r3", "conditions": {"any": [{"op": "pct", "bp": 1000},
                                                    {"attr": "beta", "op": "eq", "value": True}]},
                 "serve": {"value": "beta"}},
            ],
            "experiment": {
                "key": "checkout-v2", "salt": "exp-checkout-v2-91b2", "status": "RUNNING",
                "mode": "ab", "stickyHours": None,
                "layer": {"key": "checkout", "salt": "layer-checkout-55e1"},
                "ranges": [[0, 4999]],
                "variants": [{"key": "control", "allocationBp": 5000, "value": "control"},
                             {"key": "treatment", "allocationBp": 5000, "value": "new"}],
            },
        },
        "search": {
            "key": "search", "salt": "flag-search-0c1d", "enabled": True, "killed": False,
            "defaultValue": {"ranker": "bm25"}, "rules": [],
            "experiment": {
                "key": "search-ranker", "salt": "exp-search-ranker-4410", "status": "RUNNING",
                "mode": "ab", "stickyHours": None,
                "layer": {"key": "checkout", "salt": "layer-checkout-55e1"},
                "ranges": [[5000, 7999]],
                "variants": [{"key": "control", "allocationBp": 3334, "value": {"ranker": "bm25"}},
                             {"key": "neural", "allocationBp": 3333, "value": {"ranker": "neural"}},
                             {"key": "hybrid", "allocationBp": 3333, "value": {"ranker": "hybrid"}}],
            },
        },
        "killed-flag": {"key": "killed-flag", "salt": "s1", "enabled": True, "killed": True,
                        "defaultValue": False, "rules": [{"id": "r9", "conditions": {},
                                                          "serve": {"value": True}}]},
        "disabled-flag": {"key": "disabled-flag", "salt": "s2", "enabled": False, "killed": False,
                          "defaultValue": 0, "rules": []},
        "rollout-only": {"key": "rollout-only", "salt": "flag-rollout-9d", "enabled": True,
                         "killed": False, "defaultValue": False,
                         "rules": [{"id": "ro", "conditions": None,
                                    "serve": {"rollout": {"bp": 3000, "value": True}}}]},
    },
}


def random_ctx(rng: random.Random) -> dict:
    ctx: dict = {}
    if rng.random() > 0.05:
        ctx["user_id"] = "u-" + rand_text(rng, 1, 12)
    for attr, choices in (
        ("country", ["PK", "US", "DE", "pk", None]),
        ("plan", ["pro", "free", "team", None, 1]),
        ("age", [45, 29, "31", "30", "abc", None, 30.5, "1e2", True]),
        ("beta", [True, "true", False, None, "1", 1]),
    ):
        v = rng.choice(choices)
        if v is not None:
            ctx[attr] = v
    return ctx


def main() -> None:
    rng = random.Random(20261213)
    rows = []
    for i in range(10_000):
        salt = rand_text(rng, 0, 24) if i % 50 else ""
        user = rand_text(rng, 0, 40)
        rows.append([salt, user, bucket(salt, user)])

    murmur = []
    try:
        import mmh3  # reference C implementation
    except ImportError:  # pragma: no cover
        mmh3 = None
    for i in range(300):
        s = rand_text(rng, 0, 33)
        seed = rng.choice([0, 1, 42, 0xFFFFFFFF, rng.randint(0, 2 ** 32 - 1)])
        h = murmur3_32(s, seed)
        if mmh3 is not None:
            assert h == mmh3.hash(s.encode(), seed, signed=False), (s, seed)
        murmur.append([s, seed, h])
    for s, seed, expected in (("", 0, 0), ("", 1, 0x514E28B7), ("hello", 0, 0x248BFA47),
                              ("The quick brown fox jumps over the lazy dog", 0, 0x2E4FF723)):
        assert murmur3_32(s, seed) == expected, s
        murmur.append([s, seed, expected])

    cases = []
    flags = list(EVAL_CONFIG["flags"])
    for _ in range(2000):
        flag = rng.choice(flags)
        ctx = random_ctx(rng)
        ev = evaluate_flag(EVAL_CONFIG, flag, ctx)
        cases.append({"flag": flag, "ctx": ctx,
                      "expected": {"value": ev.value, "variant": ev.variant, "reason": ev.reason}})

    out = {
        "description": "Shared vectors: every SDK and the server must reproduce all rows. "
                       "bucket = murmur3_32(salt + ':' + user, seed 0) mod 10000.",
        "bucket_columns": ["salt", "user", "bucket"],
        "buckets": rows,
        "murmur_columns": ["input", "seed", "hash"],
        "murmur": murmur,
        "evaluation_config": EVAL_CONFIG,
        "evaluation_cases": cases,
    }
    (ROOT / "sdk" / "test_vectors.json").write_text(json.dumps(out, ensure_ascii=False) + "\n")

    # Signing fixture with a throwaway key derived from a fixed seed (test use only).
    sk = Ed25519PrivateKey.from_private_bytes(hashlib.sha256(b"trialrun-test-vectors").digest())
    pk_raw = sk.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)

    def envelope(cfg: dict) -> dict:
        payload = canonical_json(cfg)
        return {"alg": "Ed25519", "kid": "test", "payload": payload,
                "sig": base64.b64encode(sk.sign(payload.encode())).decode()}

    valid = envelope(EVAL_CONFIG)
    tampered = dict(valid)
    raw = bytearray(valid["payload"].encode())
    flip = valid["payload"].index('"defaultValue":"control"') + len('"defaultValue":"c')
    raw[flip] ^= 0x01  # one byte flipped: "control" -> "cnntrol"
    tampered["payload"] = raw.decode()
    older = envelope({**EVAL_CONFIG, "version": 41})
    fixture = {"publicKey": base64.b64encode(pk_raw).decode(), "valid": valid,
               "tampered": tampered, "older": older,
               "unsigned": {"alg": "Ed25519", "kid": "test", "payload": valid["payload"], "sig": ""}}
    (ROOT / "sdk" / "signing_fixture.json").write_text(json.dumps(fixture, ensure_ascii=False, indent=1) + "\n")
    print(f"wrote {len(rows)} bucket rows, {len(murmur)} murmur rows, {len(cases)} evaluation cases")


if __name__ == "__main__":
    main()
