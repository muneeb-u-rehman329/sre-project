"""TrialRun server-side SDK client (Python).

* Downloads the signed environment config, verifies it, evaluates flags
  locally (no network call per evaluation).
* Receives changes by server-sent events and polls every 3 s as a fallback.
* Rejects unsigned, tampered or older configs and keeps the last good one.
* Batches exposure and metric events (up to 1,000 per request). Every event
  gets its id once; retries resend the same id, so the pipeline can dedupe.
"""

from __future__ import annotations

import json
import logging
import random
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import OrderedDict, deque
from datetime import datetime, timezone
from typing import Any, Callable

from . import __version__
from .evaluate import Evaluation, evaluate_flag
from .signing import InvalidConfig, load_public_key, verify_envelope

log = logging.getLogger("trialrun_sdk")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class TrialRunClient:
    def __init__(self, sdk_key: str, base_url: str, public_key: str, *,
                 events_url: str | None = None, stream: bool = True, poll_interval: float = 3.0,
                 flush_interval: float = 1.0, max_batch: int = 1000, platform: str = "python",
                 sdk_version: str = __version__, timeout: float = 5.0,
                 on_config_change: Callable[[int], None] | None = None,
                 send_events: bool = True, start: bool = True) -> None:
        self.sdk_key = sdk_key
        self.base_url = base_url.rstrip("/")
        self.events_url = (events_url or base_url).rstrip("/")
        self._public_key = load_public_key(public_key)
        self.stream_enabled = stream
        self.poll_interval = poll_interval
        self.flush_interval = flush_interval
        self.max_batch = max_batch
        self.platform = platform
        self.sdk_version = sdk_version
        self.timeout = timeout
        self.on_config_change = on_config_change
        self.send_events = send_events

        self._lock = threading.Lock()
        self._config: dict | None = None
        self._version = -1
        self._queue: deque[dict] = deque()
        self._seen_exposures: OrderedDict[tuple[str, str], str] = OrderedDict()
        self._sticky: dict[tuple[str, str], tuple[str, float]] = {}
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self.rejected_configs = 0
        self.dropped_events = 0
        if start:
            self.start()

    # ------------------------------------------------------------ lifecycle
    def start(self, wait: float | None = 5.0) -> None:
        self._fetch_config()
        loops = [self._poll_loop, self._flush_loop]
        if self.stream_enabled:
            loops.append(self._stream_loop)
        for fn in loops:
            t = threading.Thread(target=fn, name=f"trialrun-{fn.__name__}", daemon=True)
            t.start()
            self._threads.append(t)
        if wait:
            deadline = time.monotonic() + wait
            while self._config is None and time.monotonic() < deadline:
                time.sleep(0.05)

    def close(self) -> None:
        self._stop.set()
        self.flush()

    @property
    def config_version(self) -> int:
        return self._version

    # --------------------------------------------------------------- config
    def apply_envelope(self, envelope: dict | str | bytes) -> bool:
        """Verify and install a config. Returns True if it replaced the current one."""
        try:
            config = verify_envelope(envelope, self._public_key)
        except InvalidConfig as exc:
            self.rejected_configs += 1
            log.warning("rejected config: %s", exc)
            return False
        with self._lock:
            if config["version"] <= self._version:
                return False
            self._config = config
            self._version = config["version"]
        if self.on_config_change:
            try:
                self.on_config_change(config["version"])
            except Exception:  # never let a callback break the SDK
                log.exception("on_config_change failed")
        return True

    def _request(self, path: str, *, data: bytes | None = None, headers: dict | None = None,
                 base: str | None = None, timeout: float | None = None):
        h = {"Authorization": f"Bearer {self.sdk_key}", "User-Agent": f"trialrun-python/{self.sdk_version}"}
        h.update(headers or {})
        req = urllib.request.Request((base or self.base_url) + path, data=data, headers=h,
                                     method="POST" if data is not None else "GET")
        return urllib.request.urlopen(req, timeout=timeout or self.timeout)

    def _fetch_config(self) -> None:
        try:
            with self._request("/api/config", headers={"If-None-Match": f'"{self._version}"'}) as r:
                self.apply_envelope(r.read())
        except urllib.error.HTTPError as exc:
            if exc.code != 304:
                log.debug("config poll failed: %s", exc)
        except Exception as exc:
            log.debug("config poll failed: %s", exc)

    def _poll_loop(self) -> None:
        while not self._stop.wait(self.poll_interval):
            self._fetch_config()

    def _stream_loop(self) -> None:
        backoff = 0.5
        while not self._stop.is_set():
            try:
                with self._request("/api/stream", headers={"Accept": "text/event-stream"},
                                   timeout=60) as resp:
                    backoff = 0.5
                    event, data_lines = None, []
                    for raw in resp:
                        if self._stop.is_set():
                            return
                        line = raw.decode("utf-8").rstrip("\r\n")
                        if line.startswith(":"):
                            continue  # heartbeat
                        if line == "":
                            if event == "config" and data_lines:
                                self.apply_envelope("\n".join(data_lines))
                            event, data_lines = None, []
                        elif line.startswith("event:"):
                            event = line[6:].strip()
                        elif line.startswith("data:"):
                            data_lines.append(line[5:].lstrip())
            except Exception as exc:
                log.debug("stream disconnected: %s", exc)
            if self._stop.wait(backoff + random.random() * 0.2):
                return
            backoff = min(backoff * 2, 10.0)

    # ----------------------------------------------------------- evaluation
    def evaluate(self, flag_key: str, user_id: str | None, attributes: dict | None = None,
                 track_exposure: bool = True) -> Evaluation:
        ctx: dict[str, Any] = dict(attributes or {})
        ctx["user_id"] = user_id
        config = self._config
        if config is None:
            return Evaluation(flag_key, None, None, "not_ready", -1)
        ev = evaluate_flag(config, flag_key, ctx)
        if ev.in_experiment and ev.sticky_hours:
            ev = self._apply_sticky(config, flag_key, ev, str(user_id))
        if ev.in_experiment and track_exposure and user_id is not None:
            self._track_exposure(ev, str(user_id), ctx)
        return ev

    def variation(self, flag_key: str, user_id: str | None, attributes: dict | None = None,
                  default: Any = None) -> Any:
        ev = self.evaluate(flag_key, user_id, attributes)
        return default if ev.value is None else ev.value

    def _apply_sticky(self, config: dict, flag_key: str, ev: Evaluation, uid: str) -> Evaluation:
        """Bandit mode: keep a user on the variant they saw for ``stickyHours``."""
        key = (ev.experiment or "", uid)
        now = time.time()
        held = self._sticky.get(key)
        if held and held[1] > now and held[0] != ev.variant:
            variants = config["flags"][flag_key]["experiment"]["variants"]
            for v in variants:
                if v["key"] == held[0]:
                    return Evaluation(ev.flag, v.get("value"), v["key"], ev.reason,
                                      ev.config_version, ev.experiment, True, ev.sticky_hours)
        if not held or held[1] <= now:
            self._sticky[key] = (ev.variant or "", now + float(ev.sticky_hours or 0) * 3600)
        return ev

    # --------------------------------------------------------------- events
    def _base_event(self, user_id: str, ctx: dict | None) -> dict:
        e = {"eventId": str(uuid.uuid4()), "userId": user_id, "time": _now_iso(),
             "platform": self.platform, "sdkVersion": self.sdk_version}
        if ctx and ctx.get("country"):
            e["country"] = str(ctx["country"])
        return e

    def _track_exposure(self, ev: Evaluation, user_id: str, ctx: dict) -> None:
        key = (ev.experiment or "", user_id)
        if self._seen_exposures.get(key) == ev.variant:
            return
        self._seen_exposures[key] = ev.variant or ""
        if len(self._seen_exposures) > 100_000:
            self._seen_exposures.popitem(last=False)
        e = self._base_event(user_id, ctx)
        e.update({"type": "exposure", "name": ev.experiment, "variant": ev.variant})
        self._enqueue(e)

    def track(self, user_id: str, event_name: str, value: float = 1.0,
              attributes: dict | None = None, timestamp: str | None = None) -> None:
        e = self._base_event(user_id, attributes)
        e.update({"type": "metric", "name": event_name, "value": float(value)})
        if timestamp:
            e["time"] = timestamp
        self._enqueue(e)

    def _enqueue(self, event: dict) -> None:
        if not self.send_events:
            return
        self._queue.append(event)
        if len(self._queue) >= self.max_batch:
            threading.Thread(target=self.flush, daemon=True).start()

    def _flush_loop(self) -> None:
        while not self._stop.wait(self.flush_interval):
            self.flush()

    def flush(self) -> None:
        while self._queue:
            batch = []
            while self._queue and len(batch) < self.max_batch:
                batch.append(self._queue.popleft())
            if batch:
                self._send_with_retry(batch)

    def _send_with_retry(self, batch: list[dict], attempts: int = 5) -> None:
        body = json.dumps(batch).encode()
        delay = 0.2
        for _ in range(attempts):
            try:
                with self._request("/api/events", data=body, base=self.events_url,
                                   headers={"Content-Type": "application/json"}):
                    return
            except urllib.error.HTTPError as exc:
                if exc.code != 429 and exc.code < 500:
                    self.dropped_events += len(batch)  # a 4xx will not succeed on retry
                    log.warning("events rejected (%s)", exc.code)
                    return
            except Exception as exc:
                log.debug("event send failed: %s", exc)
            time.sleep(delay + random.random() * delay)
            delay = min(delay * 2, 5.0)
        self.dropped_events += len(batch)
