"""Summarize the latest B2 pilot and apply mechanism-validation guardrails."""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from typing import Any


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results-root", type=Path, default=Path("results/raw"))
    parser.add_argument("--output-dir", type=Path, default=Path("results/analysis"))
    return parser.parse_args()


def latest_run(root: Path) -> Path:
    runs = sorted(p for p in root.glob("*-b2-pilot") if p.is_dir())
    if not runs:
        raise SystemExit("no B2 pilot result directory found")
    return runs[-1]


def metric_value(metrics: dict[str, Any], name: str, key: str, default: float = 0.0) -> float:
    value = metrics.get(name, {}).get(key, default)
    return float(value) if value is not None else default


def parse_pg_summary(sample: dict[str, Any]) -> tuple[int, int, int, dict[str, int]]:
    pg = sample.get("postgres_activity") or {}
    summary = (pg.get("summary") or {}).get("stdout", "").strip()
    total = active = idle = 0
    if summary:
        parts = summary.split("|")
        if len(parts) >= 3:
            total, active, idle = map(int, parts[:3])

    by_app: dict[str, int] = {}
    raw_apps = (pg.get("by_application") or {}).get("stdout", "")
    for line in raw_apps.splitlines():
        parts = line.strip().split("|")
        if len(parts) >= 2 and parts[0]:
            by_app[parts[0]] = int(parts[1])
    return total, active, idle, by_app


def parse_kubernetes(sample: dict[str, Any]) -> tuple[int, int, float | None]:
    command = sample.get("kubernetes") or {}
    raw = command.get("stdout", "")
    if not raw:
        return 0, 0, None
    payload = json.loads(raw)
    ready_pods = 0
    desired = 0
    hpa_cpu: float | None = None

    for item in payload.get("items", []):
        kind = item.get("kind")
        if kind == "Pod":
            labels = item.get("metadata", {}).get("labels", {})
            if labels.get("app.kubernetes.io/name") == "db-aware-service":
                conditions = item.get("status", {}).get("conditions", [])
                if any(c.get("type") == "Ready" and c.get("status") == "True" for c in conditions):
                    ready_pods += 1
        elif kind == "HorizontalPodAutoscaler" and item.get("metadata", {}).get("name") == "app-fixed-pool":
            status = item.get("status", {})
            desired = int(status.get("desiredReplicas") or status.get("currentReplicas") or 0)
            for metric in (status.get("currentMetrics") or []):
                resource = metric.get("resource", {})
                if resource.get("name") == "cpu":
                    util = resource.get("current", {}).get("averageUtilization")
                    if util is not None:
                        hpa_cpu = float(util)

    return ready_pods, desired, hpa_cpu


def main() -> int:
    args = parse_args()
    run = latest_run(args.results_root)
    args.output_dir.mkdir(parents=True, exist_ok=True)

    summary = json.loads((run / "k6-summary.json").read_text(encoding="utf-8"))
    metrics = summary.get("metrics", {})
    iterations = int(metric_value(metrics, "iterations", "count"))
    dropped = int(metric_value(metrics, "dropped_iterations", "count"))
    offered = iterations + dropped
    dropped_share = dropped / offered if offered else 0.0
    failed_rate = metric_value(metrics, "http_req_failed", "value")
    p95_ms = metric_value(metrics, "http_req_duration{expected_response:true}", "p(95)")
    p99_ms = metric_value(metrics, "http_req_duration{expected_response:true}", "p(99)")

    rows: list[dict[str, Any]] = []
    max_replicas = 0
    max_desired = 0
    max_hpa_cpu = 0.0
    max_pg_total = 0
    baseline_pg_total: int | None = None
    max_distinct_apps = 0
    observed_apps: set[str] = set()

    samples_path = run / "samples.jsonl"
    for line in samples_path.read_text(encoding="utf-8").splitlines():
        sample = json.loads(line)
        ready, desired, hpa_cpu = parse_kubernetes(sample)
        total, active, idle, by_app = parse_pg_summary(sample)
        app_names = {name for name in by_app if name not in {"<unset>", "psql"}}
        observed_apps.update(app_names)

        max_replicas = max(max_replicas, ready)
        max_desired = max(max_desired, desired)
        max_pg_total = max(max_pg_total, total)
        max_distinct_apps = max(max_distinct_apps, len(app_names))
        if baseline_pg_total is None:
            baseline_pg_total = total
        if hpa_cpu is not None:
            max_hpa_cpu = max(max_hpa_cpu, hpa_cpu)

        rows.append(
            {
                "timestamp": sample.get("timestamp"),
                "ready_replicas": ready,
                "desired_replicas": desired,
                "hpa_cpu_utilization": hpa_cpu,
                "pg_total": total,
                "pg_active": active,
                "pg_idle": idle,
                "pg_applications": json.dumps(by_app, sort_keys=True),
            }
        )

    baseline_pg_total = baseline_pg_total or 0
    session_growth = max_pg_total - baseline_pg_total
    load_generator_ok = dropped_share < 0.05
    scaled_enough = max(max_replicas, max_desired) >= 4
    distributed_enough = max_distinct_apps >= 4 or len(observed_apps) >= 4
    connections_grew = session_growth >= 10

    mechanism_validated = (
        load_generator_ok and scaled_enough and distributed_enough and connections_grew
    )

    result = {
        "run_directory": str(run),
        "iterations": iterations,
        "dropped_iterations": dropped,
        "dropped_share": dropped_share,
        "failed_request_rate": failed_rate,
        "p95_ms": p95_ms,
        "p99_ms": p99_ms,
        "max_ready_replicas": max_replicas,
        "max_desired_replicas": max_desired,
        "max_hpa_cpu_utilization": max_hpa_cpu,
        "baseline_pg_sessions": baseline_pg_total,
        "max_pg_sessions": max_pg_total,
        "pg_session_growth": session_growth,
        "max_distinct_app_connections": max_distinct_apps,
        "observed_application_names": sorted(observed_apps),
        "guardrails": {
            "load_generator_not_bottleneck": load_generator_ok,
            "hpa_reached_at_least_4_replicas": scaled_enough,
            "traffic_reached_at_least_4_app_pods": distributed_enough,
            "postgres_sessions_grew_by_at_least_10": connections_grew,
        },
        "mechanism_validated": mechanism_validated,
    }

    (args.output_dir / "b2-pilot-analysis.json").write_text(
        json.dumps(result, indent=2), encoding="utf-8"
    )
    with (args.output_dir / "b2-pilot-timeseries.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()) if rows else [])
        if rows:
            writer.writeheader()
            writer.writerows(rows)

    verdict = "VALIDATED" if mechanism_validated else "NOT YET VALIDATED"
    md = f"""# B2 pilot analysis

**Verdict: {verdict}**

- Maximum ready replicas: {max_replicas}
- Maximum desired replicas: {max_desired}
- Maximum HPA CPU utilization: {max_hpa_cpu:.1f}%
- PostgreSQL sessions: {baseline_pg_total} -> {max_pg_total}
- Maximum distinct application names with DB sessions: {max_distinct_apps}
- k6 dropped-load share: {dropped_share:.2%}
- Successful-request p95: {p95_ms:.1f} ms
- Successful-request p99: {p99_ms:.1f} ms
- Failed-request rate: {failed_rate:.2%}

## Guardrails

- Load generator not bottleneck: {load_generator_ok}
- HPA reached at least four replicas: {scaled_enough}
- Traffic reached at least four app pods: {distributed_enough}
- PostgreSQL sessions grew by at least ten: {connections_grew}

A VALIDATED verdict is a pilot go/no-go signal only. It is not a publication result.
"""
    (args.output_dir / "b2-pilot-analysis.md").write_text(md, encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
