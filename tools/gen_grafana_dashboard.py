"""Writes deploy/grafana/dashboards/trialrun.json (the demo's always-on-screen dashboard)."""
import json
from pathlib import Path

PANELS = [
    # title, unit, [(expr, legend)], width
    ("Ingest rate (events/s)", "short", [("sum(rate(trialrun_ingest_events_total[30s]))", "accepted"),
                                         ("sum(rate(trialrun_consumer_events_inserted_total[30s]))", "inserted")], 12),
    ("Kafka consumer lag", "s", [("max(trialrun_consumer_lag_seconds)", "lag (seconds)")], 6),
    ("Kafka consumer lag (events)", "short", [("sum(trialrun_consumer_lag_events)", "events behind")], 6),
    ("ClickHouse insert rate (rows/s)", "short",
     [("sum(rate(ClickHouseProfileEvents_InsertedRows[30s]))", "rows inserted")], 12),
    ("Ingest rejections (per s)", "short",
     [("sum(rate(trialrun_ingest_rejected_total[1m])) or vector(0)", "total"),
      ("sum by (reason) (rate(trialrun_ingest_rejected_total[1m]))", "{{reason}}")], 6),
    ("Producer queue", "short", [("sum(trialrun_ingest_producer_pending)", "pending")], 6),
    ("Flag evaluations (per s)", "short",
     [("sum by (reason) (rate(trialrun_flag_evaluations_total[30s]))", "{{reason}}")], 8),
    ("Config propagation to flag service (p50/p99)", "s",
     [("histogram_quantile(0.5, sum by (le) (rate(trialrun_flag_propagation_seconds_bucket[5m])))", "p50"),
      ("histogram_quantile(0.99, sum by (le) (rate(trialrun_flag_propagation_seconds_bucket[5m])))", "p99")], 8),
    ("Config version", "short", [("max by (team, env) (trialrun_flag_config_version)", "team {{team}} {{env}}")], 8),
    ("SRM detected (1 = mismatch)", "short", [("max by (experiment) (trialrun_stats_srm_detected)", "e-{{experiment}}")], 12),
    ("SRM p-value", "short", [("min by (experiment) (trialrun_stats_srm_p_value)", "e-{{experiment}}")], 12),
    ("Stats computations", "short",
     [("sum by (outcome) (increase(trialrun_stats_computations_total[5m]))", "{{outcome}}")], 12),
    ("Computation time p95", "s",
     [("histogram_quantile(0.95, sum by (le) (rate(trialrun_stats_computation_seconds_bucket[10m])))", "p95")], 12),
]


def build():
    panels, x, y, row_h = [], 0, 0, 8
    for i, (title, unit, targets, w) in enumerate(PANELS):
        if x + w > 24:
            x, y = 0, y + row_h
        panels.append({
            "id": i + 1, "type": "timeseries", "title": title,
            "gridPos": {"x": x, "y": y, "w": w, "h": row_h},
            "datasource": {"type": "prometheus", "uid": "prometheus"},
            "fieldConfig": {"defaults": {"unit": unit, "custom": {"lineWidth": 2, "fillOpacity": 8}},
                            "overrides": []},
            "options": {"legend": {"displayMode": "list", "placement": "bottom"}, "tooltip": {"mode": "multi"}},
            "targets": [{"refId": chr(65 + j), "expr": e, "legendFormat": leg,
                         "datasource": {"type": "prometheus", "uid": "prometheus"}}
                        for j, (e, leg) in enumerate(targets)],
        })
        x += w
    return {"uid": "trialrun", "title": "TrialRun — pipeline, flags and health", "schemaVersion": 39,
            "version": 1, "refresh": "5s", "time": {"from": "now-15m", "to": "now"}, "tags": ["trialrun"],
            "panels": panels}


if __name__ == "__main__":
    out = Path(__file__).resolve().parent.parent / "deploy/grafana/dashboards/trialrun.json"
    out.write_text(json.dumps(build(), indent=2))
    print(f"wrote {out}")
