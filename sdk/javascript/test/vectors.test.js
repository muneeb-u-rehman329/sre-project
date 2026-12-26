import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { murmur3_32, bucket, evaluateFlag } from "../src/index.js";

const vectors = JSON.parse(readFileSync(new URL("../../test_vectors.json", import.meta.url), "utf8"));

test("murmur3 known answers and reference values", () => {
  for (const [input, seed, hash] of vectors.murmur) assert.equal(murmur3_32(input, seed), hash, input);
});

test("all 10,000 bucket vectors match", () => {
  let mismatches = 0;
  for (const [salt, user, expected] of vectors.buckets) if (bucket(salt, user) !== expected) mismatches++;
  assert.equal(vectors.buckets.length, 10000);
  assert.equal(mismatches, 0);
});

test("evaluation vectors match the Python SDK", () => {
  for (const c of vectors.evaluation_cases) {
    const ev = evaluateFlag(vectors.evaluation_config, c.flag, c.ctx);
    assert.deepEqual({ value: ev.value, variant: ev.variant, reason: ev.reason }, c.expected, JSON.stringify(c));
  }
});

test("experiments in one layer never share a user", () => {
  const cfg = vectors.evaluation_config;
  for (let i = 0; i < 20000; i++) {
    const ctx = { user_id: `user-${i}` };
    const a = evaluateFlag(cfg, "checkout", ctx);
    const b = evaluateFlag(cfg, "search", ctx);
    assert.ok(!(a.inExperiment && b.inExperiment), `user-${i} in both experiments`);
  }
});
