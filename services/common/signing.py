"""Ed25519 signing of environment configs. The private key lives only in the
management API process (a Docker secret); everything else holds the public key."""
from __future__ import annotations

import base64

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from trialrun_sdk.signing import canonical_json, key_id


class ConfigSigner:
    def __init__(self, private_key: Ed25519PrivateKey):
        self._sk = private_key
        self.public_key: Ed25519PublicKey = private_key.public_key()
        self.key_id = key_id(self.public_key)

    @classmethod
    def from_pem(cls, pem: str | bytes) -> "ConfigSigner":
        if isinstance(pem, str):
            pem = pem.encode()
        sk = serialization.load_pem_private_key(pem, password=None)
        if not isinstance(sk, Ed25519PrivateKey):
            raise ValueError("signing key must be Ed25519")
        return cls(sk)

    @classmethod
    def generate(cls) -> "ConfigSigner":
        return cls(Ed25519PrivateKey.generate())

    def public_key_b64(self) -> str:
        raw = self.public_key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        return base64.b64encode(raw).decode()

    def private_pem(self) -> str:
        return self._sk.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()).decode()

    def envelope(self, config: dict) -> dict:
        payload = canonical_json(config)
        sig = base64.b64encode(self._sk.sign(payload.encode("utf-8"))).decode()
        return {"alg": "Ed25519", "kid": self.key_id, "payload": payload, "sig": sig}
