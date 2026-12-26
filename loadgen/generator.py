"""Load generator: simulated users -> SDK bucketing -> POST /api/events.

Each process holds a real Python SDK client (signed config over SSE + polling,
signature verified), evaluates every experiment flag for each visit exactly as an
application would, and sends exposure + metric events in batches of up to 1,000.

Fault injection for the demo:
  --srm-experiment/--srm-sdk/--srm-drop   drop treatment exposures of a share of users
                                          on one SDK version (design doc 5.3)
  --dup-rate                              resend a share of batches (same event ids)
  --late-rate                             send a share of events 50 h late (excluded)

    python -m loadgen.generator --rate 50000 --duration 300 --procs 4
"""
from __future__ import annotations

import argparse
import json
import logging
import multiprocessing as mp
import os
import queue
import random
import threading
import time
import uuid
from collections import OrderedDict
from datetime import datetime, timezone

import httpx
import orjson

from loadgen import model

log = logging.getLogger("trialrun.loadgen")


def iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Sender:
    """Background threads POSTing batches; retries 429/5xx with the same event ids."""

    def __init__(self, url: str, key: str, threads: int, stats: dict):
        self.q: queue.Queue = queue.Queue(maxsize=threads * 4)
        self.stats = stats
        self.url = url.rstrip("/") + "/api/events"
        self.key = key
        for _ in range(threads):
            threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        client = httpx.Client(headers={"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"},
                              timeout=30)
        while True:
            body, n = self.q.get()
            delay = 0.2
            for _ in range(20):
                try:
                    r = client.post(self.url, content=body)
                except httpx.TransportError:
                    self.stats["errors"] += 1
                    time.sleep(delay)
                    delay = min(delay * 2, 5)
                    continue
                if r.status_code == 202:
                    self.stats["sent"] += n
                    break
                if r.status_code in (429, 500, 502, 503, 504):
                    self.stats["retries"] += 1
                    time.sleep(float(r.headers.get("Retry-After", delay)))
                    delay = min(delay * 2, 5)
                    continue
                self.stats["rejected"] += n
                log.warning("batch rejected %s: %s", r.status_code, r.text[:300])
                break

    def send(self, events: list[dict]) -> None:
        self.q.put((orjson.dumps(events), len(events)))


def worker(idx: int, a: argparse.Namespace, out: mp.Queue | None) -> None:
    logging.basicConfig(level=logging.INFO, format=f"%(asctime)s loadgen[{idx}] %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)   # one line per batch is too much
    from trialrun_sdk.client import TrialRunClient

    keys = json.load(open(a.keys))["keys"]
    sdk_key = keys[a.key_name]
    public_key = open(a.public_key).read().strip()
    client = TrialRunClient(sdk_key, a.flags_url, public_key, stream=True, poll_interval=3.0, send_events=False,
                            start=False)
    client.start(wait=60)
    stats = {"sent": 0, "rejected": 0, "retries": 0, "errors": 0, "visits": 0, "dropped_exposures": 0}
    sender = Sender(a.ingest_url, sdk_key, a.threads, stats)
    rng = random.Random(a.seed * 1000 + idx)
    seen: OrderedDict = OrderedDict()   # exposure dedupe, like the SDK
    per_proc_rate = a.rate / a.procs
    batch: list[dict] = []
    start = time.monotonic()
    sent_events = 0
    last_report = start
    deadline = start + a.duration if a.duration else None

    def flush() -> None:
        nonlocal batch
        if not batch:
            return
        sender.send(batch)
        if a.dup_rate and rng.random() < a.dup_rate:
            sender.send(batch)           # an SDK retry: same event ids
        batch = []

    while deadline is None or time.monotonic() < deadline:
        cfg = client._config
        if cfg is None:
            time.sleep(0.5)
            continue
        u = model.user(rng.randrange(a.population))
        attrs = u.attributes()
        now_ms = int(time.time() * 1000)
        t0 = now_ms - 2000
        assignments: dict[str, str] = {}
        events: list[dict] = []
        for flag_key, flag in cfg.get("flags", {}).items():
            exp = flag.get("experiment")
            if not exp:
                continue
            ev = client.evaluate(flag_key, u.id, attrs, track_exposure=False)
            if not ev.in_experiment:
                continue
            assignments[ev.experiment] = ev.variant
            k = (ev.experiment, u.id)
            if seen.get(k) == ev.variant:
                continue
            seen[k] = ev.variant
            if len(seen) > 150_000:
                seen.popitem(last=False)
            control = next((v["key"] for v in exp.get("variants", []) if v.get("isControl")), "control")
            if (ev.experiment == a.srm_experiment and ev.variant != control and u.sdk_version == a.srm_sdk
                    and u.drop_u < a.srm_drop):
                stats["dropped_exposures"] += 1
                continue
            events.append({"eventId": str(uuid.uuid4()), "userId": u.id, "type": "exposure",
                           "name": ev.experiment, "variant": ev.variant, "timeMs": t0, **attrs})
        events += model.visit_events(u, rng, model.combined_effects(assignments), t0 + 5)
        for e in events:
            t = e.pop("timeMs")
            if a.late_rate and e["type"] == "metric" and rng.random() < a.late_rate:
                t -= 50 * 3600 * 1000     # a phone that was offline for two days
            e["time"] = iso(t)
            batch.append(e)
            if len(batch) >= a.batch:
                flush()
        stats["visits"] += 1
        sent_events += len(events)
        # pacing: stay on the target rate
        ahead = sent_events / per_proc_rate - (time.monotonic() - start)
        if ahead > 0.005:
            flush()
            time.sleep(ahead)
        if time.monotonic() - last_report > 10:
            last_report = time.monotonic()
            elapsed = last_report - start
            log.info("generated %.0f ev/s, accepted %d, retries %d, rejected %d, srm drops %d, config v%s",
                     sent_events / elapsed, stats["sent"], stats["retries"], stats["rejected"],
                     stats["dropped_exposures"], client.config_version)
            if out is not None:
                out.put((idx, dict(stats)))
    flush()
    time.sleep(2)
    if out is not None:
        out.put((idx, dict(stats)))


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    env = os.environ.get
    p.add_argument("--rate", type=float, default=float(env("LOADGEN_RATE", "5000")), help="events per second")
    p.add_argument("--duration", type=float, default=float(env("LOADGEN_DURATION", "0")), help="0 = forever")
    p.add_argument("--procs", type=int, default=int(env("LOADGEN_PROCS", "1")))
    p.add_argument("--threads", type=int, default=int(env("LOADGEN_THREADS", "4")), help="HTTP senders per process")
    p.add_argument("--batch", type=int, default=1000)
    p.add_argument("--population", type=int, default=model.POPULATION)
    p.add_argument("--flags-url", default=env("LOADGEN_FLAGS_URL", "http://nginx"))
    p.add_argument("--ingest-url", default=env("LOADGEN_INGEST_URL", "http://nginx"))
    p.add_argument("--keys", default=env("LOADGEN_KEYS", "/run/demo/keys.json"))
    p.add_argument("--key-name", default="growth/server-prod")
    p.add_argument("--public-key", default=env("TRIALRUN_PUBLIC_KEY_FILE", "/run/config/signing_key.pub"))
    p.add_argument("--srm-experiment", default=env("LOADGEN_SRM_EXPERIMENT", "onboarding-tour"))
    p.add_argument("--srm-sdk", default=env("LOADGEN_SRM_SDK", "2.3.1"))
    p.add_argument("--srm-drop", type=float, default=float(env("LOADGEN_SRM_DROP", "0.03")))
    p.add_argument("--dup-rate", type=float, default=float(env("LOADGEN_DUP_RATE", "0.01")))
    p.add_argument("--late-rate", type=float, default=float(env("LOADGEN_LATE_RATE", "0.001")))
    p.add_argument("--seed", type=int, default=int(env("LOADGEN_SEED", "1")))
    a = p.parse_args()
    if a.procs == 1:
        worker(0, a, None)
        return
    out: mp.Queue = mp.Queue()
    procs = [mp.Process(target=worker, args=(i, a, out), daemon=True) for i in range(a.procs)]
    for pr in procs:
        pr.start()
    for pr in procs:
        pr.join()


if __name__ == "__main__":
    main()
