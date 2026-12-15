"""Compare the B3 and B3b autoscaling pilot baselines.

This is a pilot analyzer: one run per baseline is descriptive evidence only.
It does not produce significance tests or superiority claims.
"""

from __future__ import annotations

import argparse
import json
import statistics
from pathlib import Path
from typing import Any


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-root", type=Path, default=Path("results/raw"))
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("results/baseline-pilot-analysis"),
    )
    return parser.parse_args()


def metric(metrics: dict[str, Any], name: str, key: str, default: float = 0.0) -> float:
    item = metrics.get(name) or {}
    value = item.get(key, default)
    return float(value) if value is not None else default


def parse_pg_summary(sample: dict[str, Any]) -> tuple[int, int]:
    pg = sample.get("postgres_activity") or {}
    stdout = ((pg.get("summary") or {}).get("stdout") or "").strip()
    if not stdout:
        return 0, 0
    parts = stdout.split("|")
    try:
        total = int(parts[0])
        active = int(parts[1]) if len(parts) > 1 else 0
        return total, active
    except ValueError:
        return 0, 0


def parse_ready_replicas(sample: dict[str, Any]) -> int:
    raw = ((sample.get("kubernetes") or {}).get("stdout") or "").strip()
    if not raw:
        return 0
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return 0

    ready = 0
    for item in payload.get("items", []):
        if item.get("kind") != "Deployment":
            continue
        metadata = item.get("metadata") or {}
        if metadata.get("name") != "app":
            continue
        status = item.get("status") or {}
        ready = max(ready, int(status.get("readyReplicas") or 0))
    return ready


def cpu_to_millicores(token: str) -> float | None:
    token = token.strip()
    if not token:
        return None
    try:
        if token.endswith("m"):
            return float(token[:-1])
        return float(token) * 1000.0
    except ValueError:
        return None


def parse_postgres_cpu(sample: dict[str, Any]) -> float | None:
    raw = ((sample.get("pod_top") or {}).get("stdout") or "")
    for line in raw.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].startswith("postgres-"):
            return cpu_to_millicores(parts[1])
    return None


def find_run(raw_root: Path, label: str) -> Path:
    matches = sorted(raw_root.glob(f"*-{label}-baseline-pilot"))
    if not matches:
        raise FileNotFoundError(f"no baseline-pilot run found for {label}")
    return matches[-1]


def summarize(run_dir: Path, label: str) -> dict[str, Any]:
    summary = json.loads((run_dir / "k6-summary.json").read_text(encoding="utf-8"))
    metrics = summary.get("metrics") or {}
    samples = [
        json.loads(line)
        for line in (run_dir / "samples.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]

    sessions: list[int] = []
    active: list[int] = []
    replicas: list[int] = []
    db_cpu: list[float] = []

    for sample in samples:
        total, active_count = parse_pg_summary(sample)
        sessions.append(total)
        active.append(active_count)
        replicas.append(parse_ready_replicas(sample))
        cpu = parse_postgres_cpu(sample)
        if cpu is not None:
            db_cpu.append(cpu)

    iterations = metric(metrics, "iterations", "count")
    dropped = metric(metrics, "dropped_iterations", "count")
    offered = iterations + dropped

    return {
        "label": label,
        "http_requests": int(metric(metrics, "http_reqs", "count")),
        "throughput_rps": metric(metrics, "http_reqs", "rate"),
        "goodput_rps": metric(metrics, "good_requests_total", "rate"),
        "failure_rate": metric(metrics, "http_req_failed", "value"),
        "dropped_share": dropped / offered if offered else 0.0,
        "http_p95_ms": metric(
            metrics, "http_req_duration{expected_response:true}", "p(95)"
        ),
        "http_p99_ms": metric(
            metrics, "http_req_duration{expected_response:true}", "p(99)"
        ),
        "db_acquire_p95_ms": metric(metrics, "db_acquire_ms", "p(95)"),
        "db_query_p95_ms": metric(metrics, "db_query_ms", "p(95)"),
        "max_ready_replicas": max(replicas, default=0),
        "max_pg_sessions": max(sessions, default=0),
        "median_pg_sessions": statistics.median(sessions) if sessions else 0,
        "max_active_db_sessions": max(active, default=0),
        "median_active_db_sessions": statistics.median(active) if active else 0,
        "max_postgres_cpu_mcores": max(db_cpu, default=0.0),
        "median_postgres_cpu_mcores": statistics.median(db_cpu) if db_cpu else 0.0,
        "run_directory": str(run_dir),
    }


def main() -> int:
    args = parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)

    rows = [
        summarize(find_run(args.raw_root, "b3-offline-fixed"), "B3 offline fixed pool=10"),
        summarize(find_run(args.raw_root, "b3b-replica-safe"), "B3b replica-safe pool=4"),
    ]

    b3, b3b = rows
    comparison = {
        "b3": b3,
        "b3b": b3b,
        "deltas_b3b_vs_b3": {
            "goodput_fraction": (
                (b3b["goodput_rps"] - b3["goodput_rps"]) / b3["goodput_rps"]
                if b3["goodput_rps"]
                else 0.0
            ),
            "p99_fraction": (
                (b3b["http_p99_ms"] - b3["http_p99_ms"]) / b3["http_p99_ms"]
                if b3["http_p99_ms"]
                else 0.0
            ),
            "max_sessions": b3b["max_pg_sessions"] - b3["max_pg_sessions"],
        },
        "interpretation_guardrail": (
            "Single-run GitHub/k3d pilot only. Use this to validate baseline behavior "
            "and choose the B5 pilot operating point; do not make superiority claims."
        ),
    }
    (args.output_dir / "baseline-pilot-analysis.json").write_text(
        json.dumps(comparison, indent=2), encoding="utf-8"
    )

    lines = [
        "# B3 vs B3b pilot",
        "",
        "| Baseline | Goodput rps | Fail % | Dropped % | HTTP p95 ms | HTTP p99 ms | DB acquire p95 ms | DB query p95 ms | Max replicas | Max PG sessions | Max active DB | DB CPU max m |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in rows:
        lines.append(
            f"| {row['label']} "
            f"| {row['goodput_rps']:.1f} "
            f"| {100 * row['failure_rate']:.2f} "
            f"| {100 * row['dropped_share']:.2f} "
            f"| {row['http_p95_ms']:.1f} "
            f"| {row['http_p99_ms']:.1f} "
            f"| {row['db_acquire_p95_ms']:.1f} "
            f"| {row['db_query_p95_ms']:.1f} "
            f"| {row['max_ready_replicas']} "
            f"| {row['max_pg_sessions']} "
            f"| {row['max_active_db_sessions']} "
            f"| {row['max_postgres_cpu_mcores']:.0f} |"
        )

    lines.extend(
        [
            "",
            "## Guardrail",
            "",
            "This is one GitHub/k3d pilot run per baseline. It is used to verify that B3 and "
            "B3b are implemented correctly and to select the next B5 pilot operating point. "
            "It is not paper-level comparative evidence.",
        ]
    )
    markdown = "\n".join(lines) + "\n"
    (args.output_dir / "baseline-pilot-analysis.md").write_text(markdown, encoding="utf-8")
    print(markdown)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
