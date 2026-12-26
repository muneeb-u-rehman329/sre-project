"""The simulated user population and the "true" effect of every demo experiment.

Shared by tools/seed.py (pre-period history for CUPED) and loadgen/generator.py
(live traffic). Everything about a user is a deterministic function of the
user id, so separate processes agree without sharing state, and a user's
pre-period behaviour correlates with their in-experiment behaviour (which is
what CUPED exploits).
"""
from __future__ import annotations

import math
import random
import uuid
import zlib
from dataclasses import dataclass

POPULATION = 100_000
PRE_PERIOD_VISITS = 6.0   # mean visits per user in the 14 days before the experiments (scaled by engagement)
PLATFORMS = (("web", 0.5), ("ios", 0.3), ("android", 0.2))
COUNTRIES = (("US", 0.4), ("PK", 0.3), ("DE", 0.3))
SDK_VERSIONS = (("2.4.0", 0.6), ("2.3.1", 0.4))

# experiment key -> variant -> multipliers on event rates / values. Control and any
# experiment not listed have no effect (an A/A comparison).
EFFECTS: dict[str, dict[str, dict[str, float]]] = {
    "checkout-v2": {"treatment": {"purchase": 1.10}},
    "one-click-pay": {"apple-pay": {"purchase": 1.04}, "card-first": {"purchase": 0.99}},
    "checkout-widget": {"treatment": {"page_load": 1.30}},           # slow: guardrail auto-stop
    "search-ranking-ml": {"treatment": {"click": 1.06}},
    "search-autocomplete": {},                                        # no effect
    "search-filters": {"chips": {"click": 1.03}, "sidebar": {"click": 0.98}},
    "onboarding-tour": {"treatment": {"signup": 1.05}},              # SRM is injected here
    "signup-copy": {"v2": {"signup": 1.08}},
    "pricing-bandit": {"annual-first": {"purchase": 1.30}, "monthly-first": {"purchase": 0.90}},
    "annual-discount": {"treatment": {"revenue": 1.06}},
}


def _pick(rng: random.Random, table) -> str:
    x = rng.random()
    for value, weight in table:
        x -= weight
        if x < 0:
            return value
    return table[-1][0]


@dataclass(frozen=True)
class User:
    id: str
    platform: str
    country: str
    sdk_version: str
    engagement: float     # multiplies purchases, clicks, searches, revenue
    speed: float          # multiplies page load time
    drop_u: float         # uniform in [0, 1): decides SRM-injection drops, per user

    def attributes(self) -> dict:
        return {"platform": self.platform, "country": self.country, "sdkVersion": self.sdk_version}


def user(n: int) -> User:
    uid = f"u-{n}"
    rng = random.Random(zlib.crc32(uid.encode()))
    return User(uid, _pick(rng, PLATFORMS), _pick(rng, COUNTRIES), _pick(rng, SDK_VERSIONS),
                engagement=math.exp(rng.gauss(0.0, 0.6)), speed=math.exp(rng.gauss(0.0, 0.25)),
                drop_u=rng.random())


def _poisson(rng: random.Random, lam: float) -> int:
    if lam <= 0:
        return 0
    k, p, limit = 0, 1.0, math.exp(-lam)
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


def visit_events(u: User, rng: random.Random, effects: dict[str, float], t_ms: int) -> list[dict]:
    """Metric events (API shape) for one visit starting at t_ms."""
    eff = effects.get
    m = u.engagement
    out: list[dict] = []

    def ev(name: str, value: float, dt: int) -> None:
        out.append({"eventId": str(uuid.uuid4()), "userId": u.id, "type": "metric", "name": name,
                    "value": round(value, 3), "timeMs": t_ms + dt, **u.attributes()})

    ev("session", 1.0, 0)
    ev("page_load", 900.0 * u.speed * eff("page_load", 1.0) * math.exp(rng.gauss(0.0, 0.15)),
       rng.randint(50, 400))
    for _ in range(_poisson(rng, 1.5 * m * eff("click", 1.0))):
        ev("click", 1.0, rng.randint(200, 1500))
    for _ in range(_poisson(rng, 0.8 * m * eff("search", 1.0))):
        ev("search", 1.0, rng.randint(200, 1500))
    if rng.random() < min(0.9, 0.04 * m * eff("purchase", 1.0)):
        ev("purchase", 45.0 * (0.7 + 0.3 * m) * eff("revenue", 1.0) * math.exp(rng.gauss(0.0, 0.5)),
           rng.randint(800, 1900))
    if rng.random() < min(0.9, 0.06 * math.sqrt(m) * eff("signup", 1.0)):
        ev("signup", 1.0, rng.randint(500, 1900))
    if rng.random() < 0.01:
        ev("error", 1.0, rng.randint(100, 1900))
    return out


def combined_effects(assignments: dict[str, str]) -> dict[str, float]:
    """Multiply the effects of every (experiment -> variant) the user is in."""
    out: dict[str, float] = {}
    for exp, variant in assignments.items():
        for name, mult in EFFECTS.get(exp, {}).get(variant, {}).items():
            out[name] = out.get(name, 1.0) * mult
    return out
