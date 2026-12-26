"""In-memory API key cache so the flag service and ingest API never query the
database on the request path. Reloaded at startup, every 30 s and on a
``trialrun:keys`` message."""
from __future__ import annotations

import threading
from dataclasses import dataclass

from sqlalchemy import select

from .auth import hash_key
from .db import Database
from .models import ApiKey


@dataclass(frozen=True)
class KeyInfo:
    id: int
    org_id: int
    team_id: int
    environment: str
    kind: str
    prod_approver: bool = False
    prefix: str = ""


class KeyCache:
    def __init__(self, db: Database | None = None):
        self.db = db
        self._keys: dict[str, KeyInfo] = {}
        self._lock = threading.Lock()

    def replace(self, keys: dict[str, KeyInfo]) -> None:
        with self._lock:
            self._keys = dict(keys)

    def reload(self) -> int:
        if self.db is None:
            return len(self._keys)
        with self.db.session() as s:
            rows = s.scalars(select(ApiKey).where(ApiKey.revoked.is_(False))).all()
            keys = {r.hash: KeyInfo(r.id, r.org_id, r.team_id, r.environment, r.kind,
                                    bool((r.scope or {}).get("prodApprover")), r.prefix) for r in rows}
        self.replace(keys)
        return len(keys)

    def lookup(self, raw: str | None) -> KeyInfo | None:
        if not raw:
            return None
        return self._keys.get(hash_key(raw))
