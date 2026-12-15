"""Analyze the first B5 adaptive-gate pilot against B3b at the same load."""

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
        "--controller-log",
        type=Path,
        default=Path("results/b5-pilot/controller.log"),
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("results/b5-pilot/analysis"),
    )
    return parser.parse_args()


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


def find_run(root: Path, label: str) -> Path:
    matches = sorted(root.glob(f"*-{label}-baseline-pilot"))
    if not matches:
        raise FileNotFoundError(label)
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
    for sample in samples:
        total, active_count = parse_pg(sample)
        sessions.append(total)
        active.append(active_count)
        replicas.append(parse_replicas(sample))

    iterations = metric(metrics, "iterations", "count")
    dropped = metric(metrics, "dropped_iterations", "count")
    offered = iterations + dropped

    return {
        "label": label,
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
        "median_active": statistics.median(active) if active else 0,
        "run_directory": str(run_dir),
    }


def parse_controller(path: Path) -> list[dict[str, Any]]:
    decisions: list[dict[str, Any]] = []
    if not path.exists():
        return decisions
    for line in path.read_text(encoding="utf-8").splitlines():
        marker = "B5_DECISION "
        if marker not in line:
            continue
        payload = line.split(marker, 1)[1]
        try:
            decisions.append(json.loads(payload))
        except json.JSONDecodeError:
            continue
    return decisions


def main() -> int:
    args = parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)

    b3b = summarize(find_run(args.raw_root, "b3b-250"), "B3b pool=4")
    b5 = summarize(find_run(args.raw_root, "b5-adaptive-250"), "B5 adaptive gate")
    decisions = parse_controller(args.controller_log)

    changes = [
        decision
        for decision in decisions
        if int(decision.get("before", 0)) != int(decision.get("gate_limit", 0))
    ]
    decreases = [
        d for d in changes if int(d["gate_limit"]) < int(d["before"])
    ]
    increases = [
        d for d in changes if int(d["gate_limit"]) > int(d["before"])
    ]
    decrease_times = [float(d["timestamp"]) for d in decreases]
    min_decrease_spacing = min(
        (b - a for a, b in zip(decrease_times, decrease_times[1:])),
        default=None,
    )
    reasons = [str(d.get("reason", "")) for d in decisions]

    pilot_gates = {
        "observed_budget_decrease": bool(decreases),
        "decrease_holdoff_respected": (
            min_decrease_spacing is None or min_decrease_spacing >= 29.0
        ),
        "observed_recovery_increase": bool(increases),
        "observed_low_growth": any(
            "database low" in reason for reason in reasons
        ),
        "observed_medium_growth": any(
            "database medium" in reason for reason in reasons
        ),
        "controller_history_present": len(decisions) >= 5,
        "b5_physical_sessions_within_80": b5["max_sessions"] <= 82,
    }

    report = {
        "b3b": b3b,
        "b5": b5,
        "controller": {
            "decision_count": len(decisions),
            "changes": changes,
            "decrease_count": len(decreases),
            "increase_count": len(increases),
            "min_decrease_spacing_seconds": min_decrease_spacing,
            "min_gate": min((int(d["gate_limit"]) for d in decisions), default=None),
            "max_gate": max((int(d["gate_limit"]) for d in decisions), default=None),
            "pilot_gates": pilot_gates,
        },
        "deltas_b5_vs_b3b": {
            "goodput_fraction": (
                (b5["goodput_rps"] - b3b["goodput_rps"]) / b3b["goodput_rps"]
                if b3b["goodput_rps"] else 0.0
            ),
            "p99_fraction": (
                (b5["http_p99_ms"] - b3b["http_p99_ms"]) / b3b["http_p99_ms"]
                if b3b["http_p99_ms"] else 0.0
            ),
            "failure_rate_pp": 100 * (b5["failure_rate"] - b3b["failure_rate"]),
        },
        "guardrail": (
            "Single-run GitHub/k3d pilot. Use for controller behavior and operating-point "
            "selection only, not a publication superiority claim."
        ),
    }
    (args.output_dir / "b5-pilot-analysis.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )

    lines = [
        "# B5 adaptive-gate pilot",
        "",
        "| Treatment | Goodput rps | Fail % | Dropped % | HTTP p95 | HTTP p99 | DB acquire p95 | DB query p95 | Admission p95 | Max replicas | Max sessions | Max active DB |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in (b3b, b5):
        lines.append(
            f"| {row['label']} | {row['goodput_rps']:.1f} "
            f"| {100 * row['failure_rate']:.2f} "
            f"| {100 * row['dropped_share']:.2f} "
            f"| {row['http_p95_ms']:.1f} "
            f"| {row['http_p99_ms']:.1f} "
            f"| {row['db_acquire_p95_ms']:.1f} "
            f"| {row['db_query_p95_ms']:.1f} "
            f"| {row['admission_wait_p95_ms']:.1f} "
            f"| {row['max_replicas']} "
            f"| {row['max_sessions']} "
            f"| {row['max_active']} |"
        )

    lines.extend(["", "## Controller pilot gates", ""])
    for name, passed in pilot_gates.items():
        lines.append(f"- {'PASS' if passed else 'MISS'}: {name}")
    lines.extend(
        [
            "",
            f"Gate changes: {len(changes)}; decreases: {len(decreases)}; increases: {len(increases)}.",
            "",
            "This run is not paper-level comparative evidence.",
        ]
    )
    markdown = "\n".join(lines) + "\n"
    (args.output_dir / "b5-pilot-analysis.md").write_text(markdown, encoding="utf-8")
    print(markdown)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
