"""Database engines and tenant-scoped sessions.

Every request session runs ``SET LOCAL trialrun.org_id / trialrun.team_id``
(via set_config(..., true)) so PostgreSQL row-level security policies apply
even if a query forgets its WHERE clause. Background workers connect with a
separate role that has BYPASSRLS.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterator

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool


@dataclass(frozen=True)
class Tenant:
    org_id: int
    team_id: int


def make_engine(url: str) -> Engine:
    if url.startswith("sqlite"):
        eng = create_engine(url, connect_args={"check_same_thread": False}, poolclass=StaticPool,
                            future=True)

        @event.listens_for(eng, "connect")
        def _fk_on(dbapi_conn, _):  # pragma: no cover - sqlite only
            dbapi_conn.execute("PRAGMA foreign_keys=ON")
        return eng
    return create_engine(url, pool_pre_ping=True, pool_size=10, max_overflow=20, future=True)


class Database:
    def __init__(self, url: str):
        self.url = url
        self.engine = make_engine(url)
        self.is_postgres = self.engine.dialect.name == "postgresql"
        self._factory = sessionmaker(self.engine, expire_on_commit=False, future=True)

    @contextmanager
    def session(self, tenant: Tenant | None = None) -> Iterator[Session]:
        """A transaction; commits on success, rolls back on error."""
        s = self._factory()
        try:
            if tenant is not None and self.is_postgres:
                s.execute(text("SELECT set_config('trialrun.org_id', :o, true), "
                               "set_config('trialrun.team_id', :t, true)"),
                          {"o": str(tenant.org_id), "t": str(tenant.team_id)})
            yield s
            s.commit()
        except BaseException:
            s.rollback()
            raise
        finally:
            s.close()

    def dispose(self) -> None:
        self.engine.dispose()
