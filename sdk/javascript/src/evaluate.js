// Flag evaluation. Mirrors sdk/python/trialrun_sdk/evaluate.py line by line.
// Order: killed -> targeting rules -> experiment -> default.
import { murmur3_32 } from "./murmur3.js";

export const BUCKETS = 10000;

export function bucket(salt, userId) {
  return murmur3_32(`${salt}:${userId}`) % BUCKETS;
}

// Same strict numeric syntax as the Python SDK.
const NUMERIC = /^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$/;

export function canonicalStr(value) {
  if (value === null || value === undefined) return null;
  if (typeof value === "boolean") return value ? "true" : "false";
  return String(value);
}

export function toNumber(value) {
  if (value === null || value === undefined || typeof value === "boolean") return null;
  if (typeof value === "number") return Number.isFinite(value) ? value : null;
  const s = String(value).trim();
  if (!NUMERIC.test(s)) return null;
  const f = Number(s);
  return Number.isFinite(f) ? f : null;
}

export function valuesEqual(a, b) {
  const x = toNumber(a);
  const y = toNumber(b);
  if (x !== null && y !== null) return x === y;
  return canonicalStr(a) === canonicalStr(b);
}

export function matchCondition(cond, ctx, salt) {
  if (!cond || Object.keys(cond).length === 0) return true;
  if ("all" in cond) return cond.all.every((c) => matchCondition(c, ctx, salt));
  if ("any" in cond) return cond.any.some((c) => matchCondition(c, ctx, salt));
  const op = cond.op;
  if (op === "pct") {
    const uid = ctx.user_id;
    if (uid === null || uid === undefined || uid === "") return false;
    return bucket(salt, String(uid)) < Math.trunc(cond.bp ?? 0);
  }
  const actual = cond.attr ? ctx[cond.attr] : undefined;
  if (actual === null || actual === undefined) return false;
  const expected = cond.value;
  if (op === "eq") return valuesEqual(actual, expected);
  if (op === "in") return (expected ?? []).some((v) => valuesEqual(actual, v));
  if (op === "gt") {
    const x = toNumber(actual);
    const y = toNumber(expected);
    return x !== null && y !== null && x > y;
  }
  return false;
}

function result(flag, value, variant, reason, configVersion, extra = {}) {
  return { flag, value, variant, reason, configVersion, experiment: null, inExperiment: false, stickyHours: null, ...extra };
}

export function evaluateFlag(config, flagKey, ctx, killedOverride = false) {
  const version = Number(config?.version ?? 0);
  const flag = config?.flags?.[flagKey];
  if (!flag) return result(flagKey, null, null, "flag_not_found", version);
  const def = flag.defaultValue ?? null;
  if (flag.killed || killedOverride) return result(flagKey, def, null, "killed", version);
  if (flag.enabled === false) return result(flagKey, def, null, "disabled", version);

  const rawUid = ctx.user_id;
  const uid = rawUid === null || rawUid === undefined || rawUid === "" ? null : String(rawUid);
  const salt = flag.salt ?? flagKey;

  for (const rule of flag.rules ?? []) {
    if (!matchCondition(rule.conditions, ctx, salt)) continue;
    const serve = rule.serve ?? {};
    const rollout = serve.rollout;
    if (rollout !== undefined && rollout !== null) {
      if (uid === null) continue;
      if (bucket(salt, uid) < Math.trunc(rollout.bp ?? 0)) {
        return result(flagKey, rollout.value ?? null, null, `rollout:${rule.id}`, version);
      }
      continue;
    }
    return result(flagKey, serve.value ?? null, null, `rule:${rule.id}`, version);
  }

  const exp = flag.experiment;
  if (exp && uid !== null && (exp.status ?? "RUNNING") === "RUNNING") {
    const layer = exp.layer ?? {};
    const lb = bucket(layer.salt ?? exp.key, uid);
    if ((exp.ranges ?? []).some(([lo, hi]) => lo <= lb && lb <= hi)) {
      const vb = bucket(exp.salt, uid);
      let cumulative = 0;
      for (const variant of exp.variants ?? []) {
        cumulative += Math.trunc(variant.allocationBp ?? 0);
        if (vb < cumulative) {
          return result(flagKey, variant.value ?? null, variant.key, `experiment:${exp.key}`, version, {
            experiment: exp.key,
            inExperiment: true,
            stickyHours: exp.stickyHours ?? null,
          });
        }
      }
    }
  }
  return result(flagKey, def, null, "default", version);
}
