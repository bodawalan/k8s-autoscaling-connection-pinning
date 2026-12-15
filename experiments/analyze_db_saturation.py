"""Analyze fixed-replica DB saturation sweep and identify a pilot knee."""

from __future__ import annotations

import argparse
import csv
import json
import statistics
from pathlib import Path
from typing import Any


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results-root", type=Path, default=Path("results/raw"))
    parser.add_argument("--output-dir", type=Path, default=Path("results/db-saturation-analysis"))
    return parser.parse_args()


def metric(metrics: dict[str, Any], name: str, key: str, default: float = 0.0) -> float:
    item = metrics.get(name) or {}
    value = item.get(key, default)
    return float(value) if value is not None else default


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


def parse_pg_total(sample: dict[str, Any]) -> int:
    pg = sample.get("postgres_activity") or {}
    summary = (pg.get("summary") or {}).get("stdout", "").strip()
    if not summary:
        return 0
    try:
        return int(summary.split("|", 1)[0])
    except ValueError:
        return 0


def postgres_cpu(sample: dict[str, Any]) -> float | None:
    raw = (sample.get("pod_top") or {}).get("stdout", "")
    for line in raw.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].startswith("postgres-"):
            return cpu_to_millicores(parts[1])
    return None


def main() -> int:
    args = parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)

    rows: list[dict[str, Any]] = []
    for run_dir in sorted(args.results_root.glob("*-db-calibration")):
        metadata_path = run_dir / "metadata.json"
        summary_path = run_dir / "k6-summary.json"
        samples_path = run_dir / "samples.jsonl"
        if not (metadata_path.exists() and summary_path.exists() and samples_path.exists()):
            continue

        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        env = metadata.get("environment_overrides") or {}
        total = int(env.get("TOTAL_DB_CONCURRENCY", "0"))
        if total <= 0:
            continue

        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        metrics = summary.get("metrics") or {}
        sample_lines = [
            json.loads(line)
            for line in samples_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

        pg_totals = [parse_pg_total(sample) for sample in sample_lines]
        db_cpu = [
            value
            for sample in sample_lines
            if (value := postgres_cpu(sample)) is not None
        ]

        rows.append(
            {
                "total_db_concurrency": total,
                "per_pod_pool": int(env.get("POOL_MAX", "0")),
                "fixed_replicas": int(env.get("FIXED_REPLICAS", "0")),
                "vus": int(env.get("VUS", "0")),
                "iterations": int(metric(metrics, "iterations", "count")),
                "throughput_rps": metric(metrics, "iterations", "rate"),
                "goodput_rps": metric(metrics, "good_requests_total", "rate"),
                "failure_rate": metric(metrics, "http_req_failed", "value"),
                "http_p95_ms": metric(
                    metrics, "http_req_duration{expected_response:true}", "p(95)"
                ),
                "http_p99_ms": metric(
                    metrics, "http_req_duration{expected_response:true}", "p(99)"
                ),
                "db_acquire_p95_ms": metric(metrics, "db_acquire_ms", "p(95)"),
                "db_acquire_p99_ms": metric(metrics, "db_acquire_ms", "p(99)"),
                "db_query_p95_ms": metric(metrics, "db_query_ms", "p(95)"),
                "db_query_p99_ms": metric(metrics, "db_query_ms", "p(99)"),
                "max_pg_sessions": max(pg_totals, default=0),
                "median_pg_sessions": statistics.median(pg_totals) if pg_totals else 0,
                "max_db_cpu_mcores": max(db_cpu, default=0.0),
                "median_db_cpu_mcores": statistics.median(db_cpu) if db_cpu else 0.0,
                "run_directory": str(run_dir),
            }
        )

    rows.sort(key=lambda row: row["total_db_concurrency"])
    if len(rows) < 3:
        raise SystemExit("need at least three completed calibration points")

    knee: dict[str, Any] | None = None
    transitions: list[dict[str, Any]] = []
    for previous, current in zip(rows, rows[1:]):
        prev_goodput = float(previous["goodput_rps"])
        prev_query = float(previous["db_query_p95_ms"])
        gain = (
            (float(current["goodput_rps"]) - prev_goodput) / prev_goodput
            if prev_goodput > 0
            else 0.0
        )
        latency_rise = (
            (float(current["db_query_p95_ms"]) - prev_query) / prev_query
            if prev_query > 0
            else 0.0
        )
        transition = {
            "from_concurrency": previous["total_db_concurrency"],
            "to_concurrency": current["total_db_concurrency"],
            "goodput_gain_fraction": gain,
            "db_query_p95_rise_fraction": latency_rise,
        }
        transitions.append(transition)

        if knee is None and gain < 0.05 and latency_rise >= 0.25:
            knee = {
                "c_sat_candidate": previous["total_db_concurrency"],
                "trigger_transition": transition,
                "candidate_failure_rate": previous["failure_rate"],
                "candidate_goodput_rps": previous["goodput_rps"],
                "candidate_db_query_p95_ms": previous["db_query_p95_ms"],
            }

    fieldnames = list(rows[0].keys())
    with (args.output_dir / "db-saturation-points.csv").open(
        "w", newline="", encoding="utf-8"
    ) as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    report = {
        "pilot_rule": (
            "Choose the previous concurrency as C_sat candidate when the next step "
            "adds <5% goodput while DB query p95 rises >=25%."
        ),
        "points": rows,
        "transitions": transitions,
        "knee": knee,
        "b_cap_status": (
            "pending D_reserved and H_boot application; use "
            "min(C_sat, D_max - D_reserved - H_boot)"
        ),
    }
    (args.output_dir / "db-saturation-analysis.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )

    lines = [
        "# PostgreSQL saturation pilot",
        "",
        "| C | Goodput rps | Fail % | DB query p95 ms | Acquire p95 ms | HTTP p99 ms | DB CPU max m | PG sessions max |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in rows:
        lines.append(
            f"| {row['total_db_concurrency']} "
            f"| {row['goodput_rps']:.1f} "
            f"| {100 * row['failure_rate']:.2f} "
            f"| {row['db_query_p95_ms']:.1f} "
            f"| {row['db_acquire_p95_ms']:.1f} "
            f"| {row['http_p99_ms']:.1f} "
            f"| {row['max_db_cpu_mcores']:.0f} "
            f"| {row['max_pg_sessions']} |"
        )

    lines.extend(["", "## Pilot knee"])
    if knee is None:
        lines.append(
            "No knee satisfied the predefined <5% goodput-gain / >=25% query-p95-rise rule. "
            "Extend or refine the sweep before choosing C_sat."
        )
    else:
        lines.append(
            f"Candidate **C_sat = {knee['c_sat_candidate']}** based on transition "
            f"{knee['trigger_transition']['from_concurrency']} -> "
            f"{knee['trigger_transition']['to_concurrency']}."
        )
        if float(knee["candidate_failure_rate"]) > 0.05:
            lines.append(
                "Warning: candidate point has >5% request failures, so it is not clean enough "
                "to freeze without a lower-load refinement run."
            )

    lines.extend(
        [
            "",
            "This is a GitHub/k3d pilot calibration, not a publication result.",
            "B_cap is not frozen until reserve/headroom terms are applied and the result is "
            "confirmed in the controlled cloud environment.",
        ]
    )
    markdown = "\n".join(lines) + "\n"
    (args.output_dir / "db-saturation-analysis.md").write_text(markdown, encoding="utf-8")
    print(markdown)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
