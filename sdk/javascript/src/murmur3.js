// MurmurHash3, x86 32-bit variant. Mirrors sdk/python/trialrun_sdk/murmur3.py.
const encoder = new TextEncoder();
const C1 = 0xcc9e2d51;
const C2 = 0x1b873593;

export function murmur3_32(input, seed = 0) {
  const data = typeof input === "string" ? encoder.encode(input) : input;
  const length = data.length;
  let h = seed >>> 0;
  const nblocks = length >>> 2;
  for (let i = 0; i < nblocks; i++) {
    const j = i << 2;
    let k = data[j] | (data[j + 1] << 8) | (data[j + 2] << 16) | (data[j + 3] << 24);
    k = Math.imul(k, C1);
    k = (k << 15) | (k >>> 17);
    k = Math.imul(k, C2);
    h ^= k;
    h = (h << 13) | (h >>> 19);
    h = (Math.imul(h, 5) + 0xe6546b64) | 0;
  }
  const tail = length & 3;
  const j = nblocks << 2;
  let k = 0;
  if (tail === 3) k ^= data[j + 2] << 16;
  if (tail >= 2) k ^= data[j + 1] << 8;
  if (tail >= 1) {
    k ^= data[j];
    k = Math.imul(k, C1);
    k = (k << 15) | (k >>> 17);
    k = Math.imul(k, C2);
    h ^= k;
  }
  h ^= length;
  h ^= h >>> 16;
  h = Math.imul(h, 0x85ebca6b);
  h ^= h >>> 13;
  h = Math.imul(h, 0xc2b2ae35);
  h ^= h >>> 16;
  return h >>> 0;
}
