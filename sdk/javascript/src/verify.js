// Ed25519 verification of signed config envelopes (WebCrypto: browsers and Node >= 18.17).
// The envelope carries the canonical JSON payload as a string; we verify those exact bytes.
const encoder = new TextEncoder();

export class InvalidConfig extends Error {}

export function base64ToBytes(b64) {
  if (typeof atob === "function") {
    const bin = atob(b64);
    const out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  }
  return Uint8Array.from(Buffer.from(b64, "base64"));
}

export async function importPublicKey(rawBase64) {
  return globalThis.crypto.subtle.importKey("raw", base64ToBytes(rawBase64.trim()), { name: "Ed25519" }, false, ["verify"]);
}

export async function verifyEnvelope(envelope, publicKey) {
  let env;
  try {
    env = typeof envelope === "string" ? JSON.parse(envelope) : envelope;
  } catch (e) {
    throw new InvalidConfig(`malformed envelope: ${e.message}`);
  }
  if (!env || env.alg !== "Ed25519") throw new InvalidConfig("unsupported or missing algorithm");
  if (typeof env.payload !== "string" || typeof env.sig !== "string") throw new InvalidConfig("malformed envelope");
  let sig;
  try {
    sig = base64ToBytes(env.sig);
  } catch {
    throw new InvalidConfig("signature is not base64");
  }
  const ok = await globalThis.crypto.subtle.verify({ name: "Ed25519" }, publicKey, sig, encoder.encode(env.payload));
  if (!ok) throw new InvalidConfig("signature does not match");
  let config;
  try {
    config = JSON.parse(env.payload);
  } catch {
    throw new InvalidConfig("payload is not JSON");
  }
  if (!config || !Number.isInteger(config.version)) throw new InvalidConfig("payload has no integer version");
  return config;
}
