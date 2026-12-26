"""Hash-chained, append-only audit log (design doc section 7).

Each row stores hash = SHA-256(previous_hash + canonical_json(row_data)), so
removing or editing a row breaks the chain. Chains are per (org, team) so a
team's chain is fully visible under row-level security. Appends take a
transaction-scoped advisory lock, so concurrent writers cannot fork the chain.
"""
from __future__ import annotations

import hashlib
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from trialrun_sdk.signing import canonical_json

from .models import AuditLog

GENESIS = "0" * 64


def jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    if isinstance(value, datetime):
        return iso(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return value


def iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _payload(row: AuditLog) -> dict:
    return {"org_id": row.org_id, "team_id": row.team_id, "environment": row.environment,
            "actor": row.actor, "entity": row.entity, "entity_id": row.entity_id,
            "action": row.action, "before": row.before, "after": row.after,
            "reason": row.reason or "", "at": iso(row.at)}


def compute_hash(prev_hash: str, row: AuditLog) -> str:
    return hashlib.sha256((prev_hash + canonical_json(_payload(row))).encode("utf-8")).hexdigest()


def _lock_key(org_id: int, team_id: int) -> int:
    return (org_id << 20) ^ team_id ^ 0x5A17


def record(session: Session, *, org_id: int, team_id: int, environment: str, actor: str,
           entity: str, entity_id: Any, action: str, before: Any = None, after: Any = None,
           reason: str = "") -> AuditLog:
    if session.get_bind().dialect.name == "postgresql":
        session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _lock_key(org_id, team_id)})
    prev = session.scalar(select(AuditLog.hash).where(
        AuditLog.org_id == org_id, AuditLog.team_id == team_id).order_by(AuditLog.id.desc()).limit(1))
    row = AuditLog(org_id=org_id, team_id=team_id, environment=environment, actor=actor,
                   entity=entity, entity_id=str(entity_id), action=action,
                   before=jsonable(before), after=jsonable(after), reason=reason or "",
                   at=datetime.now(timezone.utc), prev_hash=prev or GENESIS)
    row.hash = compute_hash(row.prev_hash, row)
    session.add(row)
    session.flush()
    return row


def verify_chain(session: Session, org_id: int, team_id: int) -> dict:
    rows = session.scalars(select(AuditLog).where(
        AuditLog.org_id == org_id, AuditLog.team_id == team_id).order_by(AuditLog.id)).all()
    prev = GENESIS
    for r in rows:
        if r.prev_hash != prev:
            return {"ok": False, "checked": len(rows), "brokenAt": r.id, "problem": "missing or reordered row"}
        if compute_hash(prev, r) != r.hash:
            return {"ok": False, "checked": len(rows), "brokenAt": r.id, "problem": "row content changed"}
        prev = r.hash
    return {"ok": True, "checked": len(rows), "head": prev}
