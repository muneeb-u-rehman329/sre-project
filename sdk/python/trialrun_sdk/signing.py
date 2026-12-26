"""Signed configuration envelopes (design doc section 7).

The management API serialises the environment config as canonical JSON
(sorted keys, no whitespace) and signs those exact bytes with Ed25519. The
envelope carries the payload as a *string*, so verifiers check the bytes they
received and only then parse them; no re-serialisation is needed and the
JavaScript SDK can verify the same envelope.

    {"alg": "Ed25519", "kid": "<key id>", "payload": "<canonical json>", "sig": "<base64>"}
"""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


class InvalidConfig(Exception):
    """The envelope is unsigned, tampered, malformed or signed by another key."""


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def load_public_key(key: str | bytes | Ed25519PublicKey) -> Ed25519PublicKey:
    """Accepts a PEM public key or the base64 of the raw 32-byte key."""
    if isinstance(key, Ed25519PublicKey):
        return key
    if isinstance(key, str):
        key = key.strip().encode()
    if key.startswith(b"-----BEGIN"):
        pk = serialization.load_pem_public_key(key)
        if not isinstance(pk, Ed25519PublicKey):
            raise ValueError("not an Ed25519 public key")
        return pk
    return Ed25519PublicKey.from_public_bytes(base64.b64decode(key))


def key_id(public_key: Ed25519PublicKey) -> str:
    raw = public_key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return hashlib.sha256(raw).hexdigest()[:16]


def verify_envelope(envelope: dict | str | bytes, public_key: Ed25519PublicKey) -> dict:
    """Verify and return the config dict, or raise InvalidConfig."""
    try:
        if isinstance(envelope, (str, bytes)):
            envelope = json.loads(envelope)
        if envelope.get("alg") != "Ed25519":
            raise InvalidConfig("unsupported or missing algorithm")
        payload = envelope["payload"]
        sig = base64.b64decode(envelope["sig"], validate=True)
    except InvalidConfig:
        raise
    except Exception as exc:  # malformed envelope
        raise InvalidConfig(f"malformed envelope: {exc}") from exc
    if not isinstance(payload, str):
        raise InvalidConfig("payload must be a string")
    try:
        public_key.verify(sig, payload.encode("utf-8"))
    except InvalidSignature as exc:
        raise InvalidConfig("signature does not match") from exc
    try:
        config = json.loads(payload)
    except ValueError as exc:
        raise InvalidConfig("payload is not JSON") from exc
    if not isinstance(config, dict) or not isinstance(config.get("version"), int):
        raise InvalidConfig("payload has no integer version")
    return config
