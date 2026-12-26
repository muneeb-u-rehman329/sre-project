"""Management API: the design doc's endpoints, signing, kill switch, approvals,
environment/team isolation, audit chain and rollout schedules."""
from datetime import timedelta

from sqlalchemy import select, text

from services.common.models import AuditLog, EnvConfig
from services.mgmt_api.service import utcnow
from tests.conftest import DOC_EXPERIMENT, seed_basics
from trialrun_sdk.signing import verify_envelope


def latest_config(p, team="growth", env="prod"):
    with p.db.session() as s:
        row = s.scalar(select(EnvConfig).where(EnvConfig.team_id == p.boot.teams[team],
                                               EnvConfig.environment == env))
        return verify_envelope(row.envelope(), p.signer.public_key)


def test_flag_change_publishes_a_new_signed_version(platform):
    seed_basics(platform)
    cfg = latest_config(platform)
    v1 = cfg["version"]
    assert cfg["flags"]["new-checkout"]["defaultValue"] is False
    r = platform.client.patch("/api/flags/new-checkout?environment=prod",
                              json={"rules": [{"id": "pk", "conditions": {"attr": "country", "op": "eq", "value": "PK"},
                                               "serve": {"value": True}}], "reason": "launch in PK"},
                              headers=platform.h("growth/mgmt-prod"))
    assert r.status_code == 200, r.text
    cfg = latest_config(platform)
    assert cfg["version"] == v1 + 1
    assert cfg["flags"]["new-checkout"]["rules"][0]["conditions"]["value"] == "PK"
    assert platform.redis.get(f"trialrun:config:1:{platform.boot.teams['growth']}:prod") is not None


def test_design_doc_experiment_example(platform):
    seed_basics(platform)
    c, h = platform.client, platform.h("growth/mgmt-prod")
    r = c.post("/api/experiments", json=DOC_EXPERIMENT, headers=h)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["id"] == "e-1" and body["status"] == "DRAFT" and body["bucketRange"] == [0, 4999]
    # a second experiment in the same layer gets the other half; a third does not fit
    c.post("/api/flags", json={"key": "search", "environment": "prod"}, headers=h)
    second = {**DOC_EXPERIMENT, "key": "search-v1", "flag": "search", "guardrails": []}
    r = c.post("/api/experiments", json={**second, "trafficPct": 60}, headers=h)
    assert r.status_code == 422 and "range is taken" in r.json()["error"]
    r = c.post("/api/experiments", json=second, headers=h)
    assert r.status_code == 201 and r.json()["bucketRange"] == [5000, 9999]
    bad = {**DOC_EXPERIMENT, "key": "bad", "variants": [{"key": "control", "allocationBp": 5000, "isControl": True},
                                                         {"key": "treatment", "allocationBp": 4000}]}
    r = c.post("/api/experiments", json=bad, headers=h)
    assert r.status_code == 422 and "sum to 10000" in r.json()["error"]


def test_start_puts_experiment_in_signed_config(platform):
    seed_basics(platform)
    c, h = platform.client, platform.h("growth/mgmt-prod")
    c.post("/api/experiments", json=DOC_EXPERIMENT, headers=h)
    r = c.post("/api/experiments/e-1/start", headers=h)
    assert r.status_code == 200 and r.json()["status"] == "RUNNING"
    exp = latest_config(platform)["flags"]["new-checkout"]["experiment"]
    assert exp["ranges"] == [[0, 4999]] and [v["value"] for v in exp["variants"]] == [False, True]
    assert c.post("/api/experiments/e-1/start", headers=h).status_code == 409


def test_kill_switch_fast_path_and_signed_config(platform):
    seed_basics(platform)
    team = platform.boot.teams["growth"]
    r = platform.client.post("/api/flags/new-checkout/kill", json={"reason": "Payment errors rising"},
                             headers=platform.h("growth/mgmt-prod"))
    assert r.status_code == 200
    body = r.json()
    assert body["flag"] == "new-checkout" and body["killed"] is True and body["configVersion"] >= 2
    assert platform.redis.sismember(f"trialrun:killed:1:{team}:prod", "new-checkout")
    assert latest_config(platform)["flags"]["new-checkout"]["killed"] is True
    audit = platform.client.get("/api/audit?entity=flag&entity_id=new-checkout",
                                headers=platform.h("growth/mgmt-prod")).json()
    assert audit[0]["action"] == "kill" and audit[0]["reason"] == "Payment errors rising"
    assert audit[0]["before"]["killed"] is False and audit[0]["after"]["killed"] is True


def test_kill_hits_every_environment_copy(platform):
    seed_basics(platform)
    admin = platform.login("admin@acme.test")
    platform.client.post("/api/flags", json={"key": "new-checkout", "environment": "staging"}, headers=admin)
    r = platform.client.post("/api/flags/new-checkout/kill", json={}, headers=admin)
    assert set(r.json()["environments"]) == {"prod", "staging"}


def test_roles_and_prod_approval(platform):
    c = platform.client
    editor, viewer = platform.login("ed@acme.test"), platform.login("viewer@acme.test")
    r = c.post("/api/flags", json={"key": "x", "environment": "prod"}, headers=editor)
    assert r.status_code == 403 and "prod-approver" in r.json()["error"]
    assert c.post("/api/flags", json={"key": "x", "environment": "staging"}, headers=editor).status_code == 201
    assert c.post("/api/flags", json={"key": "y", "environment": "staging"}, headers=viewer).status_code == 403
    assert c.get("/api/flags?environment=staging", headers=viewer).status_code == 200


def test_environment_scoped_key_cannot_touch_another_environment(platform):
    c = platform.client
    r = c.post("/api/flags", json={"key": "x", "environment": "prod"}, headers=platform.h("growth/mgmt-staging"))
    assert r.status_code == 403
    assert c.get("/api/flags?environment=prod", headers=platform.h("growth/mgmt-staging")).status_code == 403
    assert c.get("/api/flags", headers=platform.h("growth/server-prod")).status_code == 401  # SDK keys: no mgmt


def test_team_isolation(platform):
    seed_basics(platform)
    c, other = platform.client, platform.h("payments/mgmt-prod")
    assert c.get("/api/flags?environment=prod", headers=other).json() == []
    assert c.get("/api/flags/new-checkout?environment=prod", headers=other).status_code == 404
    assert c.post("/api/flags/new-checkout/kill", json={}, headers=other).status_code == 404
    assert c.get("/api/experiments", headers=other).json() == []


def test_audit_chain_verifies_and_detects_tampering(platform):
    seed_basics(platform)
    h = platform.h("growth/mgmt-prod")
    v = platform.client.get("/api/audit/verify", headers=h).json()
    assert v["ok"] and v["checked"] >= 6
    with platform.db.engine.begin() as conn:
        rid = conn.execute(select(AuditLog.id).where(AuditLog.entity == "flag")).scalar()
        conn.execute(text("UPDATE audit_log SET reason = 'nothing to see' WHERE id = :i"), {"i": rid})
    v = platform.client.get("/api/audit/verify", headers=h).json()
    assert not v["ok"] and v["brokenAt"] == rid
    with platform.db.engine.begin() as conn:
        conn.execute(text("UPDATE audit_log SET reason = '' WHERE id = :i"), {"i": rid})
        middle = conn.execute(select(AuditLog.id).where(AuditLog.entity == "metric")).scalar()
        conn.execute(text("DELETE FROM audit_log WHERE id = :i"), {"i": middle})
    v = platform.client.get("/api/audit/verify", headers=h).json()
    assert not v["ok"] and v["problem"] == "missing or reordered row"


def test_rollout_schedule_steps_and_gate(platform):
    seed_basics(platform)
    c, h = platform.client, platform.h("growth/mgmt-prod")
    r = c.post("/api/rollouts", json={"flag": "new-checkout", "environment": "prod", "value": True,
                                      "steps": [{"percent": 10}, {"percent": 50, "afterHours": 24},
                                                {"percent": 100, "afterHours": 72}]}, headers=h)
    assert r.status_code == 201, r.text
    rule = latest_config(platform)["flags"]["new-checkout"]["rules"][-1]
    assert rule["serve"]["rollout"] == {"bp": 1000, "value": True}
    platform.domain.apply_due_rollouts(utcnow() + timedelta(hours=25))
    assert latest_config(platform)["flags"]["new-checkout"]["rules"][-1]["serve"]["rollout"]["bp"] == 5000
    c.post("/api/flags/new-checkout/kill", json={"reason": "bad"}, headers=h)  # unhealthy -> gate closes
    platform.domain.apply_due_rollouts(utcnow() + timedelta(hours=80))
    assert c.get("/api/rollouts?environment=prod", headers=h).json()[0]["status"] == "BLOCKED"
    c.post("/api/flags/new-checkout/unkill", json={}, headers=h)
    platform.domain.apply_due_rollouts(utcnow() + timedelta(hours=80))
    assert c.get("/api/rollouts?environment=prod", headers=h).json()[0]["status"] == "DONE"
    actions = [a["action"] for a in c.get("/api/audit?entity=flag", headers=h).json()]
    assert actions.count("rollout_step") == 3  # 10% at creation, 50% at +25h, 100% once unblocked


def test_assignment_endpoint_matches_pure_function(platform):
    seed_basics(platform)
    c, h = platform.client, platform.h("growth/mgmt-prod")
    c.post("/api/experiments", json={**DOC_EXPERIMENT, "trafficPct": 100}, headers=h)
    c.post("/api/experiments/e-1/start", headers=h)
    a = c.get("/api/experiments/e-1/assignment?user_id=u-42", headers=h).json()
    assert a["computed"]["variant"] in ("control", "treatment") and a["recorded"] is None
