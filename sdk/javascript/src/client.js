// TrialRun JavaScript SDK client.
//
// mode "server" (Node): downloads the signed environment config, verifies it with
//   the Ed25519 public key and evaluates locally. Streams changes by SSE and polls
//   every 3 s as a fallback. Tampered, unsigned or older configs are rejected and
//   the last good config is kept.
// mode "client" (browser): client keys cannot read rules, so evaluation is done
//   by the flag service (GET /api/flags/{key}/evaluate). Events work the same.
import { evaluateFlag } from "./evaluate.js";
import { importPublicKey, verifyEnvelope, InvalidConfig } from "./verify.js";

export const SDK_VERSION = "2.4.0";

function nowIso() {
  return new Date().toISOString();
}

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

export class TrialRunClient {
  constructor({
    sdkKey,
    baseUrl,
    publicKey,
    eventsUrl,
    mode = "server",
    stream = true,
    pollInterval = 3000,
    flushInterval = 1000,
    maxBatch = 1000,
    platform = typeof window === "undefined" ? "node" : "browser",
    sdkVersion = SDK_VERSION,
    onConfigChange = null,
    fetch: fetchImpl = globalThis.fetch.bind(globalThis),
  }) {
    this.sdkKey = sdkKey;
    this.baseUrl = baseUrl.replace(/\/$/, "");
    this.eventsUrl = (eventsUrl ?? baseUrl).replace(/\/$/, "");
    this.publicKeyB64 = publicKey;
    this.mode = mode;
    this.streamEnabled = stream;
    this.pollInterval = pollInterval;
    this.flushInterval = flushInterval;
    this.maxBatch = maxBatch;
    this.platform = platform;
    this.sdkVersion = sdkVersion;
    this.onConfigChange = onConfigChange;
    this.fetch = fetchImpl;
    this.config = null;
    this.version = -1;
    this.queue = [];
    this.seenExposures = new Map();
    this.sticky = new Map();
    this.rejectedConfigs = 0;
    this.droppedEvents = 0;
    this._timers = [];
    this._abort = new AbortController();
    this._key = null;
  }

  headers(extra = {}) {
    return { Authorization: `Bearer ${this.sdkKey}`, ...extra };
  }

  async start() {
    if (this.mode === "server") {
      this._key = await importPublicKey(this.publicKeyB64);
      await this.fetchConfig();
      this._timers.push(setInterval(() => this.fetchConfig(), this.pollInterval));
    }
    if (this.streamEnabled) this._streamLoop();
    this._timers.push(setInterval(() => this.flush(), this.flushInterval));
    return this;
  }

  close() {
    this._abort.abort();
    this._timers.forEach(clearInterval);
    return this.flush();
  }

  async applyEnvelope(envelope) {
    let config;
    try {
      if (!this._key) this._key = await importPublicKey(this.publicKeyB64);
      config = await verifyEnvelope(envelope, this._key);
    } catch (e) {
      if (e instanceof InvalidConfig || e instanceof SyntaxError) {
        this.rejectedConfigs += 1;
        return false;
      }
      throw e;
    }
    if (config.version <= this.version) return false;
    this.config = config;
    this.version = config.version;
    if (this.onConfigChange) {
      try {
        this.onConfigChange(config.version);
      } catch {
        /* never let a callback break the SDK */
      }
    }
    return true;
  }

  async fetchConfig() {
    try {
      const r = await this.fetch(`${this.baseUrl}/api/config`, {
        headers: this.headers({ "If-None-Match": `"${this.version}"` }),
        signal: this._abort.signal,
      });
      if (r.status === 200) await this.applyEnvelope(await r.text());
    } catch {
      /* network errors: keep the last good config */
    }
  }

  async _streamLoop() {
    let backoff = 500;
    while (!this._abort.signal.aborted) {
      try {
        const r = await this.fetch(`${this.baseUrl}/api/stream`, {
          headers: this.headers({ Accept: "text/event-stream" }),
          signal: this._abort.signal,
        });
        if (r.ok && r.body) {
          backoff = 500;
          const reader = r.body.getReader();
          const decoder = new TextDecoder();
          let buffer = "";
          for (;;) {
            const { value, done } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });
            let idx;
            while ((idx = buffer.indexOf("\n\n")) >= 0) {
              const block = buffer.slice(0, idx);
              buffer = buffer.slice(idx + 2);
              let event = null;
              const data = [];
              for (const line of block.split("\n")) {
                if (line.startsWith(":")) continue;
                if (line.startsWith("event:")) event = line.slice(6).trim();
                else if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
              }
              if (event === "config" && data.length && this.mode === "server") await this.applyEnvelope(data.join("\n"));
              if (event === "version" && this.onConfigChange) this.onConfigChange(JSON.parse(data.join("\n")).version);
            }
          }
        }
      } catch {
        if (this._abort.signal.aborted) return;
      }
      await sleep(backoff + Math.random() * 200);
      backoff = Math.min(backoff * 2, 10000);
    }
  }

  evaluate(flagKey, userId, attributes = {}, { trackExposure = true } = {}) {
    if (!this.config) return { flag: flagKey, value: null, variant: null, reason: "not_ready", configVersion: -1 };
    const ctx = { ...attributes, user_id: userId };
    let ev = evaluateFlag(this.config, flagKey, ctx);
    if (ev.inExperiment && ev.stickyHours) ev = this._applySticky(flagKey, ev, String(userId));
    if (ev.inExperiment && trackExposure && userId !== null && userId !== undefined) this._trackExposure(ev, String(userId), ctx);
    return ev;
  }

  variation(flagKey, userId, attributes = {}, defaultValue = null) {
    const ev = this.evaluate(flagKey, userId, attributes);
    return ev.value ?? defaultValue;
  }

  async evaluateRemote(flagKey, userId, attributes = {}) {
    const qs = new URLSearchParams({ ...attributes, user_id: userId });
    const r = await this.fetch(`${this.baseUrl}/api/flags/${encodeURIComponent(flagKey)}/evaluate?${qs}`, { headers: this.headers() });
    if (!r.ok) throw new Error(`evaluate failed: ${r.status}`);
    const ev = await r.json();
    if (ev.experiment && ev.variant) this._trackExposure({ ...ev, inExperiment: true }, String(userId), attributes);
    return ev;
  }

  _applySticky(flagKey, ev, uid) {
    const key = `${ev.experiment}\u0000${uid}`;
    const now = Date.now();
    const held = this.sticky.get(key);
    if (held && held.until > now && held.variant !== ev.variant) {
      const v = this.config.flags[flagKey].experiment.variants.find((x) => x.key === held.variant);
      if (v) return { ...ev, value: v.value ?? null, variant: v.key };
    }
    if (!held || held.until <= now) this.sticky.set(key, { variant: ev.variant, until: now + ev.stickyHours * 3600_000 });
    return ev;
  }

  _baseEvent(userId, ctx) {
    const e = { eventId: globalThis.crypto.randomUUID(), userId, time: nowIso(), platform: this.platform, sdkVersion: this.sdkVersion };
    if (ctx && ctx.country) e.country = String(ctx.country);
    return e;
  }

  _trackExposure(ev, userId, ctx) {
    const key = `${ev.experiment}\u0000${userId}`;
    if (this.seenExposures.get(key) === ev.variant) return;
    this.seenExposures.set(key, ev.variant);
    if (this.seenExposures.size > 100000) this.seenExposures.delete(this.seenExposures.keys().next().value);
    this._enqueue({ ...this._baseEvent(userId, ctx), type: "exposure", name: ev.experiment, variant: ev.variant });
  }

  track(userId, name, value = 1, attributes = {}) {
    this._enqueue({ ...this._baseEvent(userId, attributes), type: "metric", name, value: Number(value) });
  }

  _enqueue(event) {
    this.queue.push(event);
    if (this.queue.length >= this.maxBatch) this.flush();
  }

  async flush() {
    while (this.queue.length) {
      const batch = this.queue.splice(0, this.maxBatch);
      await this._sendWithRetry(batch);
    }
  }

  async _sendWithRetry(batch, attempts = 5) {
    const body = JSON.stringify(batch); // event ids are fixed, so retries are safe to dedupe
    let delay = 200;
    for (let i = 0; i < attempts; i++) {
      try {
        const r = await this.fetch(`${this.eventsUrl}/api/events`, {
          method: "POST",
          headers: this.headers({ "Content-Type": "application/json" }),
          body,
          keepalive: true,
        });
        if (r.ok) return;
        if (r.status !== 429 && r.status < 500) {
          this.droppedEvents += batch.length;
          return;
        }
      } catch {
        /* retry */
      }
      await sleep(delay + Math.random() * delay);
      delay = Math.min(delay * 2, 5000);
    }
    this.droppedEvents += batch.length;
  }
}
