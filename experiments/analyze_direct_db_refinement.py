"""Analyze replicated narrow PostgreSQL saturation trials."""

from __future__ import annotations

import argparse
import csv
import json
import statistics
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input",
        type=Path,
        default=Path("results/direct-db-refinement/direct-db-refinement.json"),
    )
    parser.add_argument(
        "--resource-samples",
        type=Path,
        default=Path("results/direct-db-refinement/resource-samples.csv"),
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("results/direct-db-refinement/analysis"),
    )
    return parser.parse_args()


def parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def cpu_to_millicores(value: str) -> float | None:
    value = value.strip()
    if not value:
        return None
    try:
        if value.endswith("m"):
            return float(value[:-1])
        return float(value) * 1000.0
    except ValueError:
        return None


def load_resources(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not path.exists():
        return rows
    with path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            if not row.get("timestamp") or not row.get("pod"):
                continue
            rows.append(
                {
                    "timestamp": parse_iso(row["timestamp"]),
                    "pod": row["pod"],
                    "cpu_mcores": cpu_to_millicores(row.get("cpu", "")),
                }
            )
    return rows


def cpu_summary(
    resources: list[dict[str, Any]],
    *,
    pod_prefix: str,
    start: datetime,
    finish: datetime,
) -> tuple[float, float]:
    values = [
        float(row["cpu_mcores"])
        for row in resources
        if row["pod"].startswith(pod_prefix)
        and row["cpu_mcores"] is not None
        and start <= row["timestamp"] <= finish
    ]
    if not values:
        return 0.0, 0.0
    return statistics.median(values), max(values)


def median(values: list[float]) -> float:
    return statistics.median(values) if values else 0.0


def q1_q3(values: list[float]) -> tuple[float, float]:
    if len(values) < 2:
        value = values[0] if values else 0.0
        return value, value
    quartiles = statistics.quantiles(values, n=4, method="inclusive")
    return quartiles[0], quartiles[2]


def main() -> int:
    args = parse_args()
    payload = json.loads(args.input.read_text(encoding="utf-8"))
    resources = load_resources(args.resource_samples)

    replicate_rows: list[dict[str, Any]] = []
    groups: dict[int, list[dict[str, Any]]] = defaultdict(list)

    for index, stage in enumerate(payload["stages"], start=1):
        start = parse_iso(stage["started_at"])
        finish = parse_iso(stage["finished_at"])
        db_cpu_med, db_cpu_max = cpu_summary(
            resources, pod_prefix="postgres-", start=start, finish=finish
        )
        load_cpu_med, load_cpu_max = cpu_summary(
            resources, pod_prefix="db-direct-loadgen", start=start, finish=finish
        )
        row = {
            "stage_index": index,
            "concurrency": int(stage["concurrency"]),
            "throughput_ops_per_second": float(stage["throughput_ops_per_second"]),
            "failure_rate": float(stage["failure_rate"]),
            "p50_ms": float(stage["latency"]["p50_ms"]),
            "p95_ms": float(stage["latency"]["p95_ms"]),
            "p99_ms": float(stage["latency"]["p99_ms"]),
            "read_p95_ms": float(stage["read_latency"]["p95_ms"]),
            "write_p95_ms": float(stage["write_latency"]["p95_ms"]),
            "max_active_sessions": int(stage["max_active_sessions"]),
            "db_cpu_median_mcores": db_cpu_med,
            "db_cpu_max_mcores": db_cpu_max,
            "loadgen_cpu_median_mcores": load_cpu_med,
            "loadgen_cpu_max_mcores": load_cpu_max,
            "wait_sample_counts": json.dumps(stage["wait_sample_counts"], sort_keys=True),
        }
        replicate_rows.append(row)
        groups[row["concurrency"]].append(row)

    aggregate_rows: list[dict[str, Any]] = []
    for concurrency in sorted(groups):
        rows = groups[concurrency]
        tps = [float(row["throughput_ops_per_second"]) for row in rows]
        p95 = [float(row["p95_ms"]) for row in rows]
        p99 = [float(row["p99_ms"]) for row in rows]
        fail = [float(row["failure_rate"]) for row in rows]
        db_cpu = [float(row["db_cpu_median_mcores"]) for row in rows if row["db_cpu_median_mcores"]]
        load_cpu = [float(row["loadgen_cpu_median_mcores"]) for row in rows if row["loadgen_cpu_median_mcores"]]
        q1_tps, q3_tps = q1_q3(tps)
        q1_p95, q3_p95 = q1_q3(p95)

        aggregate_rows.append(
            {
                "concurrency": concurrency,
                "replicates": len(rows),
                "median_tps": median(tps),
                "tps_q1": q1_tps,
                "tps_q3": q3_tps,
                "median_failure_rate": median(fail),
                "median_p95_ms": median(p95),
                "p95_q1": q1_p95,
                "p95_q3": q3_p95,
                "median_p99_ms": median(p99),
                "median_db_cpu_mcores": median(db_cpu),
                "median_loadgen_cpu_mcores": median(load_cpu),
                "max_active_sessions": max(int(row["max_active_sessions"]) for row in rows),
            }
        )

    max_median_tps = max(row["median_tps"] for row in aggregate_rows)
    threshold = 0.95 * max_median_tps
    eligible = [
        row
        for row in aggregate_rows
        if row["median_tps"] >= threshold and row["median_failure_rate"] <= 0.01
    ]
    candidate = min(eligible, key=lambda row: row["concurrency"]) if eligible else None

    if candidate:
        higher = [
            row for row in aggregate_rows if row["concurrency"] > candidate["concurrency"]
        ]
        max_higher_gain = max(
            (
                (row["median_tps"] - candidate["median_tps"]) / candidate["median_tps"]
                for row in higher
            ),
            default=0.0,
        )
        next_row = next(
            (
                row
                for row in aggregate_rows
                if row["concurrency"] > candidate["concurrency"]
            ),
            None,
        )
        next_p95_rise = (
            (next_row["median_p95_ms"] - candidate["median_p95_ms"])
            / candidate["median_p95_ms"]
            if next_row and candidate["median_p95_ms"] > 0
            else 0.0
        )
    else:
        max_higher_gain = 0.0
        next_p95_rise = 0.0

    args.output_dir.mkdir(parents=True, exist_ok=True)
    with (args.output_dir / "replicates.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(replicate_rows[0].keys()))
        writer.writeheader()
        writer.writerows(replicate_rows)

    with (args.output_dir / "aggregate.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(aggregate_rows[0].keys()))
        writer.writeheader()
        writer.writerows(aggregate_rows)

    verdict = {
        "rule": (
            "C_sat candidate is the smallest tested concurrency whose median throughput "
            "across three counterbalanced replicates is >=95% of the maximum median "
            "throughput, with median failure rate <=1%. Report the maximum later-point "
            "throughput gain and the next-point p95 rise as robustness diagnostics."
        ),
        "max_median_tps": max_median_tps,
        "near_peak_threshold_tps": threshold,
        "candidate": candidate,
        "max_higher_throughput_gain_fraction": max_higher_gain,
        "next_point_p95_rise_fraction": next_p95_rise,
        "aggregate": aggregate_rows,
        "b_cap_status": "not frozen; reserve/headroom and controlled-cloud confirmation remain",
    }
    (args.output_dir / "refinement-analysis.json").write_text(
        json.dumps(verdict, indent=2), encoding="utf-8"
    )

    lines = [
        "# Direct PostgreSQL knee refinement",
        "",
        "| C | reps | median TPS | TPS IQR | fail % | median p95 ms | p95 IQR | median p99 ms | DB CPU med m | loadgen CPU med m |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in aggregate_rows:
        lines.append(
            f"| {row['concurrency']} | {row['replicates']} "
            f"| {row['median_tps']:.1f} "
            f"| {row['tps_q1']:.1f}-{row['tps_q3']:.1f} "
            f"| {100 * row['median_failure_rate']:.2f} "
            f"| {row['median_p95_ms']:.2f} "
            f"| {row['p95_q1']:.2f}-{row['p95_q3']:.2f} "
            f"| {row['median_p99_ms']:.2f} "
            f"| {row['median_db_cpu_mcores']:.0f} "
            f"| {row['median_loadgen_cpu_mcores']:.0f} |"
        )

    lines.extend(["", "## Candidate"])
    if candidate:
        lines.append(
            f"Replicate-aware pilot candidate: **C_sat = {candidate['concurrency']}**. "
            f"Its median throughput is {candidate['median_tps']:.1f} ops/s, against a "
            f"95%-of-peak threshold of {threshold:.1f} ops/s."
        )
        lines.append(
            f"Maximum throughput improvement at any higher tested concurrency: "
            f"{100 * max_higher_gain:.1f}%."
        )
        lines.append(
            f"Median p95 change at the next higher concurrency: "
            f"{100 * next_p95_rise:.1f}%."
        )
    else:
        lines.append("No clean concurrency point reached 95% of the maximum median throughput.")

    lines.extend(
        [
            "",
            "This is still a GitHub/k3d pilot. The repeated, counterbalanced design reduces "
            "checkpoint/time-order noise but does not replace controlled-cloud confirmation.",
            "",
            "Do not freeze B_cap from this file alone.",
        ]
    )
    markdown = "\n".join(lines) + "\n"
    (args.output_dir / "refinement-analysis.md").write_text(markdown, encoding="utf-8")
    print(markdown)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
