"""Aggregate four counterbalanced matched B3b-vs-B5 validation pairs."""

from __future__ import annotations

import argparse
import csv
import json
import statistics
from pathlib import Path
from typing import Any


def metric(metrics: dict[str, Any], name: str, key: str, default: float = 0.0) -> float:
    item = metrics.get(name) or {}
    value = item.get(key, default)
    return float(value) if value is not None else default


def parse_pg(sample: dict[str, Any]) -> tuple[int, int]:
    raw = (((sample.get("postgres_activity") or {}).get("summary") or {}).get("stdout") or "")
    parts = raw.strip().split("|")
    try:
        return int(parts[0]), int(parts[1])
    except (ValueError, IndexError):
        return 0, 0


def parse_replicas(sample: dict[str, Any]) -> int:
    raw = ((sample.get("kubernetes") or {}).get("stdout") or "").strip()
    if not raw:
        return 0
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return 0
    ready = 0
    for item in payload.get("items", []):
        if item.get("kind") == "Deployment" and (item.get("metadata") or {}).get("name") == "app":
            ready = max(ready, int((item.get("status") or {}).get("readyReplicas") or 0))
    return ready


def summarize(run_dir: Path, treatment: str, replicate: int, order: int) -> dict[str, Any]:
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
    for sample in samples:
        total, active_count = parse_pg(sample)
        sessions.append(total)
        active.append(active_count)
        replicas.append(parse_replicas(sample))

    iterations = metric(metrics, "iterations", "count")
    dropped = metric(metrics, "dropped_iterations", "count")
    offered = iterations + dropped

    return {
        "replicate": replicate,
        "order": order,
        "treatment": treatment,
        "goodput_rps": metric(metrics, "good_requests_total", "rate"),
        "http_rps": metric(metrics, "http_reqs", "rate"),
        "failure_rate": metric(metrics, "http_req_failed", "value"),
        "dropped_share": dropped / offered if offered else 0.0,
        "http_p95_ms": metric(metrics, "http_req_duration{expected_response:true}", "p(95)"),
        "http_p99_ms": metric(metrics, "http_req_duration{expected_response:true}", "p(99)"),
        "db_acquire_p95_ms": metric(metrics, "db_acquire_ms", "p(95)"),
        "db_query_p95_ms": metric(metrics, "db_query_ms", "p(95)"),
        "admission_wait_p95_ms": metric(metrics, "admission_wait_ms", "p(95)"),
        "max_replicas": max(replicas, default=0),
        "max_sessions": max(sessions, default=0),
        "max_active": max(active, default=0),
        "median_active": statistics.median(active) if active else 0.0,
        "run_directory": str(run_dir),
    }


def q1_q3(values: list[float]) -> tuple[float, float]:
    if len(values) < 2:
        value = values[0] if values else 0.0
        return value, value
    qs = statistics.quantiles(values, n=4, method="inclusive")
    return qs[0], qs[2]


def treatment_summary(rows: list[dict[str, Any]], treatment: str) -> dict[str, Any]:
    selected = [row for row in rows if row["treatment"] == treatment]
    metrics = [
        "goodput_rps",
        "failure_rate",
        "dropped_share",
        "http_p95_ms",
        "http_p99_ms",
        "db_acquire_p95_ms",
        "db_query_p95_ms",
        "admission_wait_p95_ms",
        "max_sessions",
        "max_active",
        "median_active",
    ]
    out: dict[str, Any] = {"treatment": treatment, "n": len(selected)}
    for name in metrics:
        values = [float(row[name]) for row in selected]
        q1, q3 = q1_q3(values)
        out[f"{name}_median"] = statistics.median(values)
        out[f"{name}_q1"] = q1
        out[f"{name}_q3"] = q3
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("results/repeated-validation"))
    args = parser.parse_args()

    rows: list[dict[str, Any]] = []
    for replicate in range(1, 5):
        rep_root = args.root / f"replicate-{replicate}" / "raw"
        for treatment in ("b3b", "b5"):
            matches = sorted(rep_root.glob(f"*-r{replicate}-{treatment}-250-baseline-pilot"))
            if len(matches) != 1:
                raise RuntimeError(
                    f"expected exactly one run for replicate={replicate} treatment={treatment}; "
                    f"found {len(matches)}"
                )
            order_file = args.root / f"replicate-{replicate}" / "order.json"
            order_payload = json.loads(order_file.read_text(encoding="utf-8"))
            order = int(order_payload["b3b_order"] if treatment == "b3b" else order_payload["b5_order"])
            rows.append(summarize(matches[0], treatment, replicate, order))

    summaries = {
        treatment: treatment_summary(rows, treatment)
        for treatment in ("b3b", "b5")
    }

    paired: list[dict[str, Any]] = []
    for replicate in range(1, 5):
        b3b = next(r for r in rows if r["replicate"] == replicate and r["treatment"] == "b3b")
        b5 = next(r for r in rows if r["replicate"] == replicate and r["treatment"] == "b5")
        paired.append(
            {
                "replicate": replicate,
                "b3b_order": b3b["order"],
                "b5_order": b5["order"],
                "goodput_delta_fraction": (
                    (b5["goodput_rps"] - b3b["goodput_rps"]) / b3b["goodput_rps"]
                    if b3b["goodput_rps"] else 0.0
                ),
                "failure_delta_pp": 100.0 * (b5["failure_rate"] - b3b["failure_rate"]),
                "p95_delta_fraction": (
                    (b5["http_p95_ms"] - b3b["http_p95_ms"]) / b3b["http_p95_ms"]
                    if b3b["http_p95_ms"] else 0.0
                ),
                "p99_delta_fraction": (
                    (b5["http_p99_ms"] - b3b["http_p99_ms"]) / b3b["http_p99_ms"]
                    if b3b["http_p99_ms"] else 0.0
                ),
            }
        )

    goodput_deltas = [p["goodput_delta_fraction"] for p in paired]
    failure_deltas = [p["failure_delta_pp"] for p in paired]
    p99_deltas = [p["p99_delta_fraction"] for p in paired]

    report = {
        "design": {
            "matched_pairs": 4,
            "counterbalanced_order": True,
            "load": "80 -> 180 -> 250 RPS, frozen workload and treatment parameters",
            "interpretation": "GitHub/k3d repeated validation; still not official publication environment",
        },
        "runs": rows,
        "treatment_summaries": summaries,
        "paired_deltas": paired,
        "paired_summary": {
            "median_goodput_delta_fraction_b5_vs_b3b": statistics.median(goodput_deltas),
            "median_failure_delta_pp_b5_vs_b3b": statistics.median(failure_deltas),
            "median_p99_delta_fraction_b5_vs_b3b": statistics.median(p99_deltas),
            "b5_goodput_better_pairs": sum(x > 0 for x in goodput_deltas),
            "b5_failure_better_pairs": sum(x < 0 for x in failure_deltas),
            "b5_p99_better_pairs": sum(x < 0 for x in p99_deltas),
        },
        "guardrail": (
            "Do not change frozen B5 parameters based on these repetitions merely to obtain "
            "a favorable result. A repeatable negative result is a valid scientific outcome."
        ),
    }

    out = args.root / "analysis"
    out.mkdir(parents=True, exist_ok=True)
    (out / "repeated-validation.json").write_text(json.dumps(report, indent=2), encoding="utf-8")

    with (out / "runs.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    lines = [
        "# Repeated matched B3b vs B5 validation",
        "",
        "| Rep | B3b order | B5 order | B3b goodput | B5 goodput | B3b fail % | B5 fail % | B3b p99 ms | B5 p99 ms |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for replicate in range(1, 5):
        b3b = next(r for r in rows if r["replicate"] == replicate and r["treatment"] == "b3b")
        b5 = next(r for r in rows if r["replicate"] == replicate and r["treatment"] == "b5")
        lines.append(
            f"| {replicate} | {b3b['order']} | {b5['order']} "
            f"| {b3b['goodput_rps']:.1f} | {b5['goodput_rps']:.1f} "
            f"| {100*b3b['failure_rate']:.2f} | {100*b5['failure_rate']:.2f} "
            f"| {b3b['http_p99_ms']:.1f} | {b5['http_p99_ms']:.1f} |"
        )

    ps = report["paired_summary"]
    lines.extend(
        [
            "",
            "## Paired summary",
            "",
            f"- Median B5 goodput change vs B3b: {100*ps['median_goodput_delta_fraction_b5_vs_b3b']:.1f}%",
            f"- Median B5 failure-rate change vs B3b: {ps['median_failure_delta_pp_b5_vs_b3b']:.2f} percentage points",
            f"- Median B5 p99 change vs B3b: {100*ps['median_p99_delta_fraction_b5_vs_b3b']:.1f}%",
            f"- B5 higher goodput in {ps['b5_goodput_better_pairs']}/4 pairs",
            f"- B5 lower failure rate in {ps['b5_failure_better_pairs']}/4 pairs",
            f"- B5 lower p99 in {ps['b5_p99_better_pairs']}/4 pairs",
            "",
            "These are repeated GitHub/k3d validation results, not the final controlled-environment paper matrix.",
        ]
    )
    markdown = "\n".join(lines) + "\n"
    (out / "repeated-validation.md").write_text(markdown, encoding="utf-8")
    print(markdown)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
