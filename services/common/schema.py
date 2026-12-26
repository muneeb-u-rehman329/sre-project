"""Create the PostgreSQL schema, roles, row-level security and grants.

Run once as the owner (superuser) role by tools/init_db.py. Idempotent.
"""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Engine

from .models import TENANT_TABLES, Base

_POLICY = ("org_id = NULLIF(current_setting('trialrun.org_id', true), '')::int "
           "AND team_id = NULLIF(current_setting('trialrun.team_id', true), '')::int")


def _quote(pw: str) -> str:
    return "'" + pw.replace("'", "''") + "'"


def security_statements(app_password: str, worker_password: str) -> list[str]:
    stmts = [
        """DO $$ BEGIN
             IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'trialrun_app') THEN
               CREATE ROLE trialrun_app LOGIN NOBYPASSRLS; END IF;
             IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'trialrun_worker') THEN
               CREATE ROLE trialrun_worker LOGIN BYPASSRLS; END IF;
           END $$""",
        f"ALTER ROLE trialrun_app WITH LOGIN NOBYPASSRLS PASSWORD {_quote(app_password)}",
        f"ALTER ROLE trialrun_worker WITH LOGIN BYPASSRLS PASSWORD {_quote(worker_password)}",
        "GRANT USAGE ON SCHEMA public TO trialrun_app, trialrun_worker",
        "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO trialrun_app, trialrun_worker",
        "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO trialrun_app, trialrun_worker",
        # The audit trail is append-only for every application role.
        "REVOKE UPDATE, DELETE, TRUNCATE ON audit_log FROM trialrun_app, trialrun_worker",
        """CREATE OR REPLACE FUNCTION audit_log_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
           BEGIN RAISE EXCEPTION 'audit_log is append-only'; END $$""",
        "DROP TRIGGER IF EXISTS audit_log_no_change ON audit_log",
        """CREATE TRIGGER audit_log_no_change BEFORE UPDATE OR DELETE ON audit_log
           FOR EACH ROW EXECUTE FUNCTION audit_log_immutable()""",
    ]
    for table in TENANT_TABLES + ["env_config"]:
        stmts += [
            f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY",
            f"DROP POLICY IF EXISTS tenant_isolation ON {table}",
            f"CREATE POLICY tenant_isolation ON {table} USING ({_POLICY}) WITH CHECK ({_POLICY})",
        ]
    return stmts


def create_schema(engine: Engine, app_password: str = "app", worker_password: str = "worker") -> None:
    Base.metadata.create_all(engine)
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as conn:
        for stmt in security_statements(app_password, worker_password):
            conn.execute(text(stmt))
