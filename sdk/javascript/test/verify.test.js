import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { TrialRunClient, verifyEnvelope, importPublicKey, InvalidConfig } from "../src/index.js";

const fx = JSON.parse(readFileSync(new URL("../../signing_fixture.json", import.meta.url), "utf8"));

test("valid envelope verifies", async () => {
  const key = await importPublicKey(fx.publicKey);
  const cfg = await verifyEnvelope(fx.valid, key);
  assert.equal(cfg.version, 42);
});

test("tampered and unsigned envelopes are rejected", async () => {
  const key = await importPublicKey(fx.publicKey);
  await assert.rejects(verifyEnvelope(fx.tampered, key), InvalidConfig);
  await assert.rejects(verifyEnvelope(fx.unsigned, key), InvalidConfig);
});

test("client keeps the last good config on tampered or older input", async () => {
  const client = new TrialRunClient({ sdkKey: "k", baseUrl: "http://unused", publicKey: fx.publicKey, stream: false });
  assert.equal(await client.applyEnvelope(fx.valid), true);
  assert.equal(await client.applyEnvelope(fx.tampered), false);
  assert.equal(await client.applyEnvelope(fx.older), false);
  assert.equal(client.version, 42);
  assert.equal(client.rejectedConfigs, 1);
  assert.equal(client.evaluate("killed-flag", "u1").reason, "killed");
});
