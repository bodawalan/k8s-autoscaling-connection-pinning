"""Pre-official static logical-gate capacity calibration; not B5 superiority evidence.

Design: two reversed-order blocks, B3b plus gates 8/16/32/64/80 at
the unchanged 250-RPS mixed-workload shape. Static gates isolate the
application-level admission capacity from the adaptive policy.
"""
from __future__ import annotations

import argparse
import json
import statistics
from pathlib import Path

LEVELS = (8, 16, 32, 64, 80)
TREATMENTS = ("b3b",) + tuple(f"gate{level}" for level in LEVELS)


def m(metrics: dict, name: str, field: str, default: float = 0.0) -> float:
    item = metrics.get(name) or {}
    return float(item.get(field, default) or 0.0)


def pg_counts(sample: dict) -> tuple[int, int, int]:
    postgres = sample.get("postgres_activity") or {}
    raw = ((postgres.get("summary") or {}).get("stdout") or "").strip()
    try:
        total, active = [int(x) for x in raw.split("|")[:2]]
    except (ValueError, IndexError):
        total, active = 0, 0
    app_total = 0
    by_app = ((postgres.get("by_application") or {}).get("stdout") or "")
    for line in by_app.splitlines():
        fields = line.split("|")
        if len(fields) >= 2 and (
            fields[0].startswith("app-") or fields[0].startswith("db-aware-service")
        ):
            try:
                app_total += int(fields[1])
            except ValueError:
                pass
    return total, active, app_total


def controller_stats(path: Path, expected_gate: int) -> dict:
    if not path.exists():
        return {"valid": False, "reason": "missing controller log"}
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if "B5_DECISION " in line:
            try:
                records.append(json.loads(line.split("B5_DECISION ", 1)[1]))
            except json.JSONDecodeError:
                continue
    gates = [int(d["gate_limit"]) for d in records]
    return {
        "valid": bool(gates) and all(g == expected_gate for g in gates),
        "observations": len(records),
        "gate_min": min(gates) if gates else None,
        "gate_max": max(gates) if gates else None,
        "max_active_gate": max((int(d.get("active_gate", 0)) for d in records), default=0),
        "max_waiting": max((int(d.get("waiting", 0)) for d in records), default=0),
        "max_admission_rejections_window": max(
            (int(d.get("admission_rejections", 0)) for d in records), default=0
        ),
    }


def read_run(root: Path, rep: int, treatment: str, order: int) -> dict:
    matches = list((root / "raw").glob(f"*-r{rep}-{treatment}-250-baseline-pilot"))
    if len(matches) != 1:
        raise RuntimeError(f"replicate {rep} {treatment}: expected 1 run, got {len(matches)}")
    path = matches[0]
    summary = json.loads((path / "k6-summary.json").read_text(encoding="utf-8"))
    metrics = summary["metrics"]
    metadata = json.loads((path / "metadata.json").read_text(encoding="utf-8"))
    samples = [
        json.loads(line) for line in (path / "samples.jsonl").read_text(
            encoding="utf-8"
        ).splitlines() if line.strip()
    ]
    counts = [pg_counts(sample) for sample in samples]
    iterations = m(metrics, "iterations", "count")
    dropped = m(metrics, "dropped_iterations", "count")
    offered = iterations + dropped
    gate = None if treatment == "b3b" else int(treatment[4:])
    controller = controller_stats(root / f"{treatment}-controller.log", gate) if gate else None
    valid = (
        metadata.get("k6_returncode") == 0
        and len(samples) >= 10
        and (controller is None or controller["valid"])
    )
    return {
        "replicate": rep,
        "treatment": treatment,
        "order": order,
        "valid": valid,
        "k6_returncode": metadata.get("k6_returncode"),
        "sample_count": len(samples),
        "goodput_rps": m(metrics, "good_requests_total", "rate"),
        "failure_rate": m(metrics, "http_req_failed", "value"),
        "dropped_share": dropped / offered if offered else 1.0,
        "http_p95_ms": m(metrics, "http_req_duration{expected_response:true}", "p(95)"),
        "http_p99_ms": m(metrics, "http_req_duration{expected_response:true}", "p(99)"),
        "db_acquire_p95_ms": m(metrics, "db_acquire_ms", "p(95)"),
        "db_query_p95_ms": m(metrics, "db_query_ms", "p(95)"),
        "admission_wait_p95_ms": m(metrics, "admission_wait_ms", "p(95)"),
        "max_total_sessions": max((c[0] for c in counts), default=0),
        "max_active_sessions": max((c[1] for c in counts), default=0),
        "max_application_sessions": max((c[2] for c in counts), default=0),
        "controller": controller,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("results/b5-gate-capacity"))
    args = parser.parse_args()
    runs = []
    for rep in (1, 2):
        block = args.root / f"replicate-{rep}"
        order = json.loads((block / "order.json").read_text(encoding="utf-8"))["order"]
        if sorted(order) != sorted(TREATMENTS):
            raise RuntimeError(f"replicate {rep}: unexpected treatment order {order}")
        for index, treatment in enumerate(order, 1):
            runs.append(read_run(block, rep, treatment, index))

    comparisons = []
    for gate in LEVELS:
        treatment = f"gate{gate}"
        paired = []
        for rep in (1, 2):
            baseline = next(r for r in runs if r["replicate"] == rep and r["treatment"] == "b3b")
            candidate = next(r for r in runs if r["replicate"] == rep and r["treatment"] == treatment)
            paired.append({
                "replicate": rep,
                "goodput_ratio": candidate["goodput_rps"] / baseline["goodput_rps"]
                if baseline["goodput_rps"] else None,
                "failure_delta_pp": 100 * (candidate["failure_rate"] - baseline["failure_rate"]),
                "p99_ratio": candidate["http_p99_ms"] / baseline["http_p99_ms"]
                if baseline["http_p99_ms"] else None,
                "db_query_p95_ratio": candidate["db_query_p95_ms"] / baseline["db_query_p95_ms"]
                if baseline["db_query_p95_ms"] else None,
                "valid": baseline["valid"] and candidate["valid"],
                "generator_not_limited": (
                    baseline["dropped_share"] <= 0.01 and candidate["dropped_share"] <= 0.01
                ),
                "session_budget_safe": candidate["max_application_sessions"] <= 80,
            })
        # Predeclared exploratory calibration gate, not a performance superiority test.
        # Require both blocks and no k6 generator limitation before freezing a candidate.
        eligible = all(
            p["valid"] and p["generator_not_limited"] and p["session_budget_safe"]
            and p["goodput_ratio"] is not None and p["goodput_ratio"] >= 0.95
            and p["failure_delta_pp"] <= 1.0
            and next(r for r in runs if r["replicate"] == p["replicate"]
                     and r["treatment"] == treatment)["failure_rate"] <= 0.01
            and p["p99_ratio"] is not None and p["p99_ratio"] <= 1.10
            and p["db_query_p95_ratio"] is not None and p["db_query_p95_ratio"] <= 2.0
            for p in paired
        )
        comparisons.append({"gate": gate, "eligible": eligible, "paired": paired})

    candidates = [c["gate"] for c in comparisons if c["eligible"]]
    report = {
        "design": {
            "phase": "pre-official diagnostic calibration, not B5-v2 treatment",
            "blocks": 2,
            "order": ["b3b", "gate8", "gate16", "gate32", "gate64", "gate80"],
            "reverse_order_second_block": True,
            "offered_peak_rps": 250,
            "static_gate_levels": list(LEVELS),
            "frozen": "B5-v2 pressure policy, admission timeout, controller timing, HPA, per-pod pool=4, B_cap=80",
            "reset": "truncate and reseed the same 100k-row calibration table, restart app, reset HPA to two pods",
            "candidate_rule": (
                "smallest gate passing BOTH blocks: complete/valid k6, dropped <=1% in "
                "both baseline and candidate, app sessions <=80, goodput >=95% of "
                "paired B3b, failure <=1% absolute and <=B3b+1pp, successful p99 "
                "<=110% of B3b, DB query p95 <=200% of B3b"
            ),
        },
        "runs": runs,
        "comparisons": comparisons,
        "candidate_gate": min(candidates) if candidates else None,
        "interpretation": (
            "Exploratory gate-capacity calibration only. A candidate does not establish "
            "B5 superiority or justify retrospective changes to B5-v1/v2."
        ),
    }
    out = args.root / "analysis"
    out.mkdir(parents=True, exist_ok=True)
    (out / "capacity.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    lines = [
        "# Static admission-gate capacity calibration",
        "",
        "All runs are exploratory GitHub/k3d pilots; no paper-level claim.",
        "",
        "| Block | Treatment | Goodput/s | Failure % | Dropped % | p99 ms | Query p95 ms | Admission p95 ms | Max app sessions | Valid |",
        "|---:|---|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for r in sorted(runs, key=lambda r: (r["replicate"], r["order"])):
        lines.append(
            f"| {r['replicate']} | {r['treatment']} | {r['goodput_rps']:.1f} "
            f"| {100*r['failure_rate']:.2f} | {100*r['dropped_share']:.2f} "
            f"| {r['http_p99_ms']:.1f} | {r['db_query_p95_ms']:.1f} "
            f"| {r['admission_wait_p95_ms']:.1f} | {r['max_application_sessions']} "
            f"| {r['valid']} |"
        )
    lines += [
        "",
        f"Predeclared candidate gate: {report['candidate_gate']}",
        "",
        "No eligible gate means no capacity parameter is frozen from this pilot.",
    ]
    markdown = "\n".join(lines) + "\n"
    (out / "capacity.md").write_text(markdown, encoding="utf-8")
    print(markdown)


if __name__ == "__main__":
    main()
