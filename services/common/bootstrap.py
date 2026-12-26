"""Create an organisation, its teams, users and API keys directly in the database.
Used by tools/seed.py (first admin has to come from somewhere) and by the tests."""
from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import select

from . import audit
from .auth import hash_password, new_api_key
from .db import Database
from .models import ApiKey, Org, Team, User


@dataclass
class Bootstrapped:
    org_id: int
    teams: dict[str, int] = field(default_factory=dict)
    users: dict[str, int] = field(default_factory=dict)
    keys: dict[str, str] = field(default_factory=dict)   # name -> raw key (shown once)


def bootstrap(db: Database, org: str, teams: dict[str, dict], password: str = "trialrun") -> Bootstrapped:
    """teams = {"growth": {"users": [("alice@x", "admin", True), ...],
                           "keys": [("prod-server", "SERVER", "prod", False), ...]}}"""
    with db.session() as s:
        o = s.scalar(select(Org).where(Org.name == org))
        if o is None:
            o = Org(name=org)
            s.add(o)
            s.flush()
        out = Bootstrapped(o.id)
        for team_name, spec in teams.items():
            t = s.scalar(select(Team).where(Team.org_id == o.id, Team.name == team_name))
            if t is None:
                t = Team(org_id=o.id, name=team_name, require_prod_approval=spec.get("require_prod_approval", True))
                s.add(t)
                s.flush()
            out.teams[team_name] = t.id
            for email, role, approver in spec.get("users", []):
                u = s.scalar(select(User).where(User.email == email))
                if u is None:
                    u = User(org_id=o.id, team_id=t.id, email=email, name=email.split("@")[0], role=role,
                             prod_approver=approver, password_hash=hash_password(password))
                    s.add(u)
                    s.flush()
                out.users[email] = u.id
            for name, kind, env, approver in spec.get("keys", []):
                raw, prefix, h = new_api_key(kind, env)
                k = ApiKey(org_id=o.id, team_id=t.id, environment=env, kind=kind, name=name, prefix=prefix,
                           hash=h, scope={"prodApprover": approver})
                s.add(k)
                s.flush()
                audit.record(s, org_id=o.id, team_id=t.id, environment=env, actor="system:bootstrap",
                             entity="api_key", entity_id=k.id, action="create",
                             after={"name": name, "kind": kind, "environment": env, "prefix": prefix})
                out.keys[f"{team_name}/{name}"] = raw
        return out
