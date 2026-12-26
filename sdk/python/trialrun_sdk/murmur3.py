"""MurmurHash3, x86 32-bit variant (public domain algorithm by Austin Appleby).

Written by hand so the Python SDK, the JavaScript SDK and the server produce
bit-identical results; sdk/test_vectors.json proves it in CI.
"""

from __future__ import annotations

_C1 = 0xCC9E2D51
_C2 = 0x1B873593
_MASK = 0xFFFFFFFF


def _rotl32(x: int, r: int) -> int:
    return ((x << r) | (x >> (32 - r))) & _MASK


def murmur3_32(data: bytes | str, seed: int = 0) -> int:
    if isinstance(data, str):
        data = data.encode("utf-8")
    length = len(data)
    h = seed & _MASK
    nblocks = length // 4
    for i in range(nblocks):
        j = i * 4
        k = data[j] | (data[j + 1] << 8) | (data[j + 2] << 16) | (data[j + 3] << 24)
        k = (k * _C1) & _MASK
        k = _rotl32(k, 15)
        k = (k * _C2) & _MASK
        h ^= k
        h = _rotl32(h, 13)
        h = (h * 5 + 0xE6546B64) & _MASK
    tail = length & 3
    k = 0
    j = nblocks * 4
    if tail == 3:
        k ^= data[j + 2] << 16
    if tail >= 2:
        k ^= data[j + 1] << 8
    if tail >= 1:
        k ^= data[j]
        k = (k * _C1) & _MASK
        k = _rotl32(k, 15)
        k = (k * _C2) & _MASK
        h ^= k
    h ^= length
    h ^= h >> 16
    h = (h * 0x85EBCA6B) & _MASK
    h ^= h >> 13
    h = (h * 0xC2B2AE35) & _MASK
    h ^= h >> 16
    return h
