"""Analyze two counterbalanced matched B3b-vs-B5-v2 pilot pairs."""

from __future__ import annotations

import argparse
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
    for sample in samples:
        total, active_count = parse_pg(sample)
        sessions.append(total)
        active.append(active_count)

    iterations = metric(metrics, "iterations", "count")
    dropped = metric(metrics, "dropped_iterations", "count")
    offered = iterations + dropped
    return {
        "replicate": replicate,
        "order": order,
        "treatment": treatment,
        "goodput_rps": metric(metrics, "good_requests_total", "rate"),
        "failure_rate": metric(metrics, "http_req_failed", "value"),
        "dropped_share": dropped / offered if offered else 0.0,
        "http_p95_ms": metric(metrics, "http_req_duration{expected_response:true}", "p(95)"),
        "http_p99_ms": metric(metrics, "http_req_duration{expected_response:true}", "p(99)"),
        "db_acquire_p95_ms": metric(metrics, "db_acquire_ms", "p(95)"),
        "db_query_p95_ms": metric(metrics, "db_query_ms", "p(95)"),
        "admission_wait_p95_ms": metric(metrics, "admission_wait_ms", "p(95)"),
        "max_sessions": max(sessions, default=0),
        "max_active": max(active, default=0),
        "median_active": statistics.median(active) if active else 0.0,
    }


def parse_controller(path: Path) -> list[dict[str, Any]]:
    decisions: list[dict[str, Any]] = []
    if not path.exists():
        return decisions
    for line in path.read_text(encoding="utf-8").splitlines():
        marker = "B5_DECISION "
        if marker not in line:
            continue
        try:
            decisions.append(json.loads(line.split(marker, 1)[1]))
        except json.JSONDecodeError:
            continue
    return decisions


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("results/b5-v2-pilot"))
    args = parser.parse_args()

    rows: list[dict[str, Any]] = []
    controller_summaries: list[dict[str, Any]] = []

    for rep in (1, 2):
        root = args.root / f"replicate-{rep}"
        order = json.loads((root / "order.json").read_text(encoding="utf-8"))
        raw = root / "raw"
        for treatment in ("b3b", "b5v2"):
            matches = sorted(raw.glob(f"*-r{rep}-{treatment}-250-baseline-pilot"))
            if len(matches) != 1:
                raise RuntimeError(f"expected one run for rep={rep} treatment={treatment}; got {len(matches)}")
            rows.append(
                summarize(
                    matches[0],
                    treatment,
                    rep,
                    int(order[f"{treatment}_order"]),
                )
            )
        decisions = parse_controller(root / "b5-controller.log")
        changes = [
            d for d in decisions
            if int(d.get("before", 0)) != int(d.get("gate_limit", 0))
        ]
        controller_summaries.append({
            "replicate": rep,
            "decision_count": len(decisions),
            "min_gate": min((int(d.get("gate_limit", 0)) for d in decisions), default=None),
            "max_gate": max((int(d.get("gate_limit", 0)) for d in decisions), default=None),
            "decreases": sum(int(d.get("gate_limit", 0)) < int(d.get("before", 0)) for d in changes),
            "increases": sum(int(d.get("gate_limit", 0)) > int(d.get("before", 0)) for d in changes),
            "max_db_wait_fraction": max((float(d.get("db_wait_fraction", 0.0)) for d in decisions), default=0.0),
        })

    paired: list[dict[str, Any]] = []
    for rep in (1, 2):
        b3b = next(r for r in rows if r["replicate"] == rep and r["treatment"] == "b3b")
        b5 = next(r for r in rows if r["replicate"] == rep and r["treatment"] == "b5v2")
        paired.append({
            "replicate": rep,
            "goodput_delta_fraction": (
                (b5["goodput_rps"] - b3b["goodput_rps"]) / b3b["goodput_rps"]
                if b3b["goodput_rps"] else 0.0
            ),
            "failure_delta_pp": 100.0 * (b5["failure_rate"] - b3b["failure_rate"]),
            "p99_delta_fraction": (
                (b5["http_p99_ms"] - b3b["http_p99_ms"]) / b3b["http_p99_ms"]
                if b3b["http_p99_ms"] else 0.0
            ),
        })

    report = {
        "design": {
            "treatment": "B5-v2 soft-Gsat pressure classification",
            "matched_pairs": 2,
            "counterbalanced": True,
            "unchanged": [
                "gate bounds 1..8",
                "initial gate 8",
                "decrease factor 0.75",
                "30s decrease holdoff",
                "45s increase cooldown",
                "0.4s admission timeout",
                "250 RPS workload",
                "B3b physical pool 4",
            ],
            "changed": (
                "active concurrency relative to G_sat is telemetry only; "
                "DB_HIGH requires corroboration among query latency, physical-session "
                "pressure, and PostgreSQL wait-state fraction"
            ),
        },
        "runs": rows,
        "paired": paired,
        "controller": controller_summaries,
        "summary": {
            "median_goodput_delta_fraction": statistics.median(
                [p["goodput_delta_fraction"] for p in paired]
            ),
            "median_failure_delta_pp": statistics.median(
                [p["failure_delta_pp"] for p in paired]
            ),
            "median_p99_delta_fraction": statistics.median(
                [p["p99_delta_fraction"] for p in paired]
            ),
        },
        "guardrail": (
            "Pilot redesign validation only. Do not call B5-v2 superior from these two pairs. "
            "If service-level collapse remains, preserve the negative result rather than tuning to win."
        ),
    }

    out = args.root / "analysis"
    out.mkdir(parents=True, exist_ok=True)
    (out / "b5-v2-pilot.json").write_text(json.dumps(report, indent=2), encoding="utf-8")

    lines = [
        "# B5-v2 matched pilot",
        "",
        "| Rep | B3b goodput | B5-v2 goodput | B3b fail % | B5-v2 fail % | B3b p99 | B5-v2 p99 | B5-v2 admission p95 |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for rep in (1, 2):
        b3b = next(r for r in rows if r["replicate"] == rep and r["treatment"] == "b3b")
        b5 = next(r for r in rows if r["replicate"] == rep and r["treatment"] == "b5v2")
        lines.append(
            f"| {rep} | {b3b['goodput_rps']:.1f} | {b5['goodput_rps']:.1f} "
            f"| {100*b3b['failure_rate']:.2f} | {100*b5['failure_rate']:.2f} "
            f"| {b3b['http_p99_ms']:.1f} | {b5['http_p99_ms']:.1f} "
            f"| {b5['admission_wait_p95_ms']:.1f} |"
        )
    lines.extend([
        "",
        f"Median B5-v2 goodput change: {100*report['summary']['median_goodput_delta_fraction']:.1f}%",
        f"Median B5-v2 failure-rate change: {report['summary']['median_failure_delta_pp']:.2f} pp",
        f"Median B5-v2 p99 change: {100*report['summary']['median_p99_delta_fraction']:.1f}%",
        "",
        "This is a pre-official redesign pilot, not paper-level comparative evidence.",
    ])
    markdown = "\n".join(lines) + "\n"
    (out / "b5-v2-pilot.md").write_text(markdown, encoding="utf-8")
    print(markdown)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
