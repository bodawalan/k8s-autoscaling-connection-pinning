"""Analyze the direct PostgreSQL saturation sweep and identify a pilot knee."""

from __future__ import annotations

import argparse
import csv
import json
import statistics
from datetime import datetime
from pathlib import Path
from typing import Any


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input",
        type=Path,
        default=Path("results/direct-db-saturation/direct-db-saturation.json"),
    )
    parser.add_argument(
        "--resource-samples",
        type=Path,
        default=Path("results/direct-db-saturation/resource-samples.csv"),
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("results/direct-db-saturation/analysis"),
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
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    with path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            if not row.get("timestamp") or not row.get("pod"):
                continue
            rows.append(
                {
                    "timestamp": parse_iso(row["timestamp"]),
                    "pod": row["pod"],
                    "cpu_mcores": cpu_to_millicores(row.get("cpu", "")),
                    "memory": row.get("memory", ""),
                }
            )
    return rows


def summarize_cpu(
    resources: list[dict[str, Any]],
    *,
    pod_prefix: str,
    started_at: datetime,
    finished_at: datetime,
) -> tuple[float, float]:
    values = [
        float(row["cpu_mcores"])
        for row in resources
        if row["pod"].startswith(pod_prefix)
        and row["cpu_mcores"] is not None
        and started_at <= row["timestamp"] <= finished_at
    ]
    if not values:
        return 0.0, 0.0
    return statistics.median(values), max(values)


def choose_knee(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Predefined pilot rule with a near-peak guard against early noisy knees."""

    if len(rows) < 3:
        return None

    max_throughput = max(float(row["throughput_ops_per_second"]) for row in rows)
    for current, nxt in zip(rows, rows[1:]):
        current_tps = float(current["throughput_ops_per_second"])
        next_tps = float(nxt["throughput_ops_per_second"])
        current_p95 = float(current["p95_ms"])
        next_p95 = float(nxt["p95_ms"])

        gain = (next_tps - current_tps) / current_tps if current_tps > 0 else 0.0
        rise = (next_p95 - current_p95) / current_p95 if current_p95 > 0 else 0.0
        near_peak = current_tps >= 0.90 * max_throughput
        clean = float(current["failure_rate"]) <= 0.01

        if near_peak and clean and gain < 0.05 and rise >= 0.25:
            return {
                "c_sat_candidate": current["concurrency"],
                "next_concurrency": nxt["concurrency"],
                "goodput_gain_fraction": gain,
                "p95_rise_fraction": rise,
                "current_fraction_of_max_throughput": (
                    current_tps / max_throughput if max_throughput else 0.0
                ),
            }
    return None


def main() -> int:
    args = parse_args()
    payload = json.loads(args.input.read_text(encoding="utf-8"))
    resources = load_resources(args.resource_samples)
    rows: list[dict[str, Any]] = []

    for stage in payload["stages"]:
        started = parse_iso(stage["started_at"])
        finished = parse_iso(stage["finished_at"])
        db_cpu_median, db_cpu_max = summarize_cpu(
            resources,
            pod_prefix="postgres-",
            started_at=started,
            finished_at=finished,
        )
        load_cpu_median, load_cpu_max = summarize_cpu(
            resources,
            pod_prefix="db-direct-loadgen",
            started_at=started,
            finished_at=finished,
        )
        latency = stage["latency"]
        read_latency = stage["read_latency"]
        write_latency = stage["write_latency"]
        rows.append(
            {
                "concurrency": int(stage["concurrency"]),
                "throughput_ops_per_second": float(stage["throughput_ops_per_second"]),
                "failure_rate": float(stage["failure_rate"]),
                "p50_ms": float(latency["p50_ms"]),
                "p95_ms": float(latency["p95_ms"]),
                "p99_ms": float(latency["p99_ms"]),
                "read_p95_ms": float(read_latency["p95_ms"]),
                "write_p95_ms": float(write_latency["p95_ms"]),
                "max_active_sessions": int(stage["max_active_sessions"]),
                "max_worker_sessions": int(stage["max_worker_sessions"]),
                "db_cpu_median_mcores": db_cpu_median,
                "db_cpu_max_mcores": db_cpu_max,
                "loadgen_cpu_median_mcores": load_cpu_median,
                "loadgen_cpu_max_mcores": load_cpu_max,
                "wait_sample_counts": json.dumps(stage["wait_sample_counts"], sort_keys=True),
            }
        )

    rows.sort(key=lambda item: item["concurrency"])
    knee = choose_knee(rows)
    max_row = max(rows, key=lambda row: row["throughput_ops_per_second"])

    args.output_dir.mkdir(parents=True, exist_ok=True)
    with (args.output_dir / "direct-db-points.csv").open(
        "w", newline="", encoding="utf-8"
    ) as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    report = {
        "method": {
            "hot_path": "direct asyncpg clients -> PostgreSQL",
            "workload": "90% shard aggregate reads / 10% primary-key updates",
            "knee_rule": (
                "Choose current C when current throughput is >=90% of sweep maximum, "
                "current failure rate <=1%, and the next point adds <5% throughput "
                "while p95 rises >=25%."
            ),
        },
        "points": rows,
        "maximum_throughput_point": max_row,
        "knee": knee,
        "b_cap_status": "not frozen; reserve/headroom and controlled-cloud confirmation remain",
    }
    (args.output_dir / "direct-db-analysis.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )

    lines = [
        "# Direct PostgreSQL saturation pilot",
        "",
        "| C | TPS | Fail % | p95 ms | p99 ms | Read p95 | Write p95 | DB CPU med/max m | Loadgen CPU med/max m | Active sessions |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in rows:
        lines.append(
            f"| {row['concurrency']} "
            f"| {row['throughput_ops_per_second']:.1f} "
            f"| {100 * row['failure_rate']:.2f} "
            f"| {row['p95_ms']:.2f} "
            f"| {row['p99_ms']:.2f} "
            f"| {row['read_p95_ms']:.2f} "
            f"| {row['write_p95_ms']:.2f} "
            f"| {row['db_cpu_median_mcores']:.0f}/{row['db_cpu_max_mcores']:.0f} "
            f"| {row['loadgen_cpu_median_mcores']:.0f}/{row['loadgen_cpu_max_mcores']:.0f} "
            f"| {row['max_active_sessions']} |"
        )

    lines.extend(
        [
            "",
            f"Maximum observed throughput: **{max_row['throughput_ops_per_second']:.1f} ops/s "
            f"at C={max_row['concurrency']}**.",
            "",
            "## Pilot knee",
        ]
    )
    if knee:
        lines.append(
            f"Candidate **C_sat = {knee['c_sat_candidate']}** before transition to "
            f"C={knee['next_concurrency']} (throughput change "
            f"{100 * knee['goodput_gain_fraction']:.1f}%, p95 change "
            f"{100 * knee['p95_rise_fraction']:.1f}%)."
        )
    else:
        lines.append(
            "No point met the predefined near-peak + throughput/latency knee rule. "
            "Do not choose C_sat from this sweep; extend or refine the concurrency range."
        )

    lines.extend(
        [
            "",
            "This run is a DB-direct GitHub/k3d pilot. It isolates PostgreSQL from the HTTP path, "
            "but the database and load generator still share the hosted runner. Confirm the "
            "candidate in the controlled cloud environment before freezing B_cap.",
            "",
            "B_cap remains pending the explicit D_reserved and H_boot terms.",
        ]
    )
    markdown = "\n".join(lines) + "\n"
    (args.output_dir / "direct-db-analysis.md").write_text(markdown, encoding="utf-8")
    print(markdown)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
