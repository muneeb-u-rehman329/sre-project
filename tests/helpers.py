"""Traffic generation for service tests: users are bucketed by the real SDK code."""
import random
import uuid
from datetime import datetime, timedelta, timezone

from trialrun_sdk.evaluate import evaluate_flag


def iso(dt: datetime) -> str:
    if dt.tzinfo is None:  # naive datetimes (e.g. from SQLite) are UTC
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def generate(config: dict, flag: str, users: int, behaviour, *, seed: int = 1, start: datetime | None = None,
             sdk_versions=(("2.4.0", 0.6), ("2.3.1", 0.4)), drop=None) -> list[dict]:
    """API-shaped events (camelCase). ``behaviour(variant, rng)`` returns [(event, value, seconds_after)].
    ``drop(variant, sdk_version, rng)`` -> True to drop an exposure (SRM injection)."""
    rng = random.Random(seed)
    t0 = start or datetime.now(timezone.utc) - timedelta(hours=2)
    out = []
    for i in range(users):
        uid = f"user-{seed}-{i}"
        ev = evaluate_flag(config, flag, {"user_id": uid})
        if not ev.in_experiment:
            continue
        sdk = rng.choices([v for v, _ in sdk_versions], [w for _, w in sdk_versions])[0]
        ctx = {"platform": rng.choice(["web", "ios", "android"]), "country": rng.choice(["PK", "US", "DE"]),
               "sdkVersion": sdk}
        t = t0 + timedelta(seconds=rng.uniform(0, 3000))
        if not (drop and drop(ev.variant, sdk, rng)):
            out.append({"eventId": str(uuid.uuid4()), "userId": uid, "type": "exposure", "name": ev.experiment,
                        "variant": ev.variant, "time": iso(t), **ctx})
        for name, value, after in behaviour(ev.variant, rng):
            out.append({"eventId": str(uuid.uuid4()), "userId": uid, "type": "metric", "name": name,
                        "value": value, "time": iso(t + timedelta(seconds=after)), **ctx})
    return out


def to_rows(events: list[dict], org_id: int = 1, env: str = "prod", ingest_lag_s: float = 1.0) -> list[dict]:
    """API events -> stored rows (what the ingest API + consumer produce)."""
    rows = []
    for e in events:
        t = datetime.fromisoformat(e["time"].replace("Z", "+00:00"))
        rows.append({"event_id": e["eventId"], "org_id": org_id, "environment": env, "user_id": e["userId"],
                     "type": e["type"], "name": e["name"], "variant": e.get("variant", ""),
                     "value": e.get("value", 0.0), "event_time": t,
                     "ingest_time": t + timedelta(seconds=ingest_lag_s), "platform": e.get("platform", ""),
                     "country": e.get("country", ""), "sdk_version": e.get("sdkVersion", "")})
    return rows
