"""End to end: SDK bucketing -> events -> broker -> consumer -> event store ->
stats computation -> results API. Covers SRM, guardrail auto-stop, bandit mode
and frozen final results."""
from datetime import timedelta, timezone

import pytest
from sqlalchemy import select

from services.common.broker import MemoryBroker, MemorySource
from services.common.models import EnvConfig, Experiment
from services.consumer.worker import BatchWorker
from services.ingest_api.app import BATCH, to_record
from services.stats_service.compute import Computer
from tests.conftest import DOC_EXPERIMENT, seed_basics
from tests.helpers import generate
from trialrun_sdk.signing import verify_envelope


def config(p):
    with p.db.session() as s:
        row = s.scalar(select(EnvConfig).where(EnvConfig.team_id == p.boot.teams["growth"],
                                               EnvConfig.environment == "prod"))
        return verify_envelope(row.envelope(), p.signer.public_key)


def start(p, **overrides):
    seed_basics(p)
    h = p.h("growth/mgmt-prod")
    body = {**DOC_EXPERIMENT, "trafficPct": 100, **overrides}
    r = p.client.post("/api/experiments", json=body, headers=h)
    assert r.status_code == 201, r.text
    assert p.client.post(f"/api/experiments/{r.json()['id']}/start", headers=h).status_code == 200
    with p.db.session() as s:  # backdate the start so generated traffic lies in the past
        e = s.scalar(select(Experiment).where(Experiment.key == body["key"]))
        e.start_at = e.start_at.replace(tzinfo=timezone.utc) - timedelta(hours=2)
        return e.id, e.start_at


def ingest(p, events):
    """Through the real ingest record format, a broker and the batch consumer."""
    broker = MemoryBroker()
    parsed = BATCH.validate_python(events)
    import time
    broker.produce_many([to_record(e, 1, "prod", int(time.time() * 1000)) for e in parsed])
    BatchWorker(MemorySource(broker), p.store, batch_size=5000).drain()


def behaviour(conv, load_ms):
    def f(variant, rng):
        out = [("page_load", rng.gauss(load_ms[variant], 150), 1)]
        if rng.random() < conv[variant]:
            out.append(("purchase", round(rng.uniform(10, 90), 2), 60))
        return out
    return f


def results(p, eid):
    return p.client.get(f"/api/experiments/e-{eid}/results", headers=p.h("growth/mgmt-prod")).json()


def test_real_effect_detected_with_doc_result_shape(platform):
    eid, t0 = start(platform, guardrails=[])
    ingest(platform, generate(config(platform), "new-checkout", 30_000,
                              behaviour({"control": 0.10, "treatment": 0.13}, {"control": 900, "treatment": 900}),
                              start=t0 + timedelta(seconds=1)))
    out = Computer(platform.db, platform.store, platform.publisher, bayes_draws=20_000, seed=1).compute(eid)
    assert out.srm["ok"] and out.decision == "ship:treatment"
    r = results(platform, eid)
    m = r["metrics"][0]
    assert r["health"]["srm"]["ok"] and m["metric"] == "purchase_conversion"
    assert m["significant"] and m["relativeEffect"] == pytest.approx(0.3, abs=0.1)
    assert m["ci"][0] > 0 and m["pValue"] < 0.05 and m["bayes"]["prob_treatment_better"] > 0.99
    assert {"control", "treatment", "relativeEffect", "ci", "pValue", "significant", "varianceReduction"} <= set(m)


def test_injected_ratio_mismatch_detected_and_explained(platform):
    eid, t0 = start(platform, guardrails=[])
    drop = lambda variant, sdk, rng: variant == "treatment" and sdk == "2.3.1" and rng.random() < 0.15  # noqa
    ingest(platform, generate(config(platform), "new-checkout", 20_000,
                              behaviour({"control": 0.1, "treatment": 0.1}, {"control": 900, "treatment": 900}),
                              start=t0 + timedelta(seconds=1), drop=drop))
    out = Computer(platform.db, platform.store, platform.publisher, bayes_draws=5000, seed=1).compute(eid)
    assert not out.srm["ok"] and out.srm["pValue"] < 0.001 and "srm_detected" in out.actions
    top = out.srm["breakdown"][0]
    assert (top["dimension"], top["value"]) == ("sdk_version", "2.3.1")
    r = results(platform, eid)
    assert r["metrics"] == [] and "hiddenReason" in r and r["health"]["status"] == "SRM_DETECTED"
    notes = platform.client.get("/api/notifications", headers=platform.h("growth/mgmt-prod")).json()
    assert notes[0]["kind"] == "SRM_DETECTED" and "sdk_version=2.3.1" in notes[0]["message"]


def test_slow_treatment_auto_stopped_by_guardrail(platform):
    eid, t0 = start(platform)
    ingest(platform, generate(config(platform), "new-checkout", 8_000,
                              behaviour({"control": 0.1, "treatment": 0.1}, {"control": 900, "treatment": 1200}),
                              start=t0 + timedelta(seconds=1)))
    out = Computer(platform.db, platform.store, platform.publisher, bayes_draws=5000, seed=1).compute(eid)
    assert "auto_stopped" in out.actions and out.decision == "stop_guardrail_breached"
    g = out.guardrails[0]
    assert g["breached"] and g["harmLowerBound"] > 0.05
    exp = platform.client.get(f"/api/experiments/e-{eid}", headers=platform.h("growth/mgmt-prod")).json()
    assert exp["status"] == "STOPPED" and exp["health"] == "GUARDRAIL_BREACHED"
    assert {v["key"]: v["allocationBp"] for v in exp["variants"]} == {"control": 10000, "treatment": 0}
    assert config(platform)["flags"]["new-checkout"]["experiment"] is None  # propagated like the kill switch
    audit = platform.client.get("/api/audit?entity=experiment", headers=platform.h("growth/mgmt-prod")).json()
    stop = next(a for a in audit if a["action"] == "auto_stop")
    assert stop["actor"] == "system:stats-service" and stop["after"]["evidence"][0]["metric"] == "page_load_ms"


def test_bandit_mode_shifts_traffic_and_hides_pvalues(platform):
    eid, t0 = start(platform, key="checkout-bandit", mode="bandit", guardrails=[],
                    variants=[{"key": "control", "allocationBp": 3334, "isControl": True},
                              {"key": "b", "allocationBp": 3333}, {"key": "c", "allocationBp": 3333}])
    ingest(platform, generate(config(platform), "new-checkout", 15_000,
                              behaviour({"control": 0.05, "b": 0.055, "c": 0.09}, {"control": 900, "b": 900, "c": 900}),
                              start=t0 + timedelta(seconds=1)))
    out = Computer(platform.db, platform.store, platform.publisher, seed=1).compute(eid)
    assert "bandit_reallocated" in out.actions
    alloc = out.bandit["allocationBp"]
    assert alloc["c"] > 6000 and min(alloc.values()) >= 500 and sum(alloc.values()) == 10_000
    cfg_alloc = {v["key"]: v["allocationBp"] for v in config(platform)["flags"]["new-checkout"]["experiment"]["variants"]}
    assert cfg_alloc == alloc
    r = results(platform, eid)
    assert r["metrics"][0]["pValue"] is None and r["bandit"]["probBest"]["c"] > 0.9


def test_sequential_state_carries_and_final_result_is_frozen(platform):
    eid, t0 = start(platform, guardrails=[])
    ingest(platform, generate(config(platform), "new-checkout", 5_000,
                              behaviour({"control": 0.1, "treatment": 0.1}, {"control": 900, "treatment": 900}),
                              start=t0 + timedelta(seconds=1)))
    comp = Computer(platform.db, platform.store, platform.publisher, bayes_draws=5000, seed=1)
    comp.compute(eid)
    second = comp.compute(eid)
    assert next(iter(second.seq_states.values()))["looks"] == 2
    h = platform.h("growth/mgmt-prod")
    assert platform.client.post(f"/api/experiments/e-{eid}/stop", headers=h).status_code == 200
    assert comp.due_experiments() == [eid]
    final = comp.compute(eid)
    assert "completed" in final.actions
    r = results(platform, eid)
    assert r["isFinal"] and r["dataCutoff"] and r["status"] == "COMPLETED"
    with pytest.raises(RuntimeError):
        comp.compute(eid, final=True)
