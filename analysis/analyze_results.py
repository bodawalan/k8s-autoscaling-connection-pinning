"""Summarize measured k6 runs and generate a simple latency figure.

Only completed runs with metadata.json and k6-summary.json are included. This module
never substitutes synthetic values for missing measurements.
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any

RUN_FIELDS = [
    "run_id", "label", "workload", "started_at", "elapsed_seconds",
    "http_reqs_count", "http_reqs_rate", "http_req_failed_rate",
    "latency_avg_ms", "latency_med_ms", "latency_p90_ms", "latency_p95_ms",
    "latency_max_ms",
]


def metric(summary: dict[str, Any], name: str, key: str) -> float | None:
    value = summary.get("metrics", {}).get(name, {}).get("values", {}).get(key)
    return float(value) if isinstance(value, int | float) else None


def load_run(directory: Path) -> dict[str, Any] | None:
    metadata_path = directory / "metadata.json"
    summary_path = directory / "k6-summary.json"
    if not metadata_path.is_file() or not summary_path.is_file():
        return None
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    if metadata.get("k6_returncode") != 0:
        return None
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    return {
        "run_id": metadata.get("run_id"),
        "label": metadata.get("label"),
        "workload": metadata.get("workload"),
        "started_at": metadata.get("started_at"),
        "elapsed_seconds": metadata.get("elapsed_seconds"),
        "http_reqs_count": metric(summary, "http_reqs", "count"),
        "http_reqs_rate": metric(summary, "http_reqs", "rate"),
        "http_req_failed_rate": metric(summary, "http_req_failed", "rate"),
        "latency_avg_ms": metric(summary, "http_req_duration", "avg"),
        "latency_med_ms": metric(summary, "http_req_duration", "med"),
        "latency_p90_ms": metric(summary, "http_req_duration", "p(90)"),
        "latency_p95_ms": metric(summary, "http_req_duration", "p(95)"),
        "latency_max_ms": metric(summary, "http_req_duration", "max"),
    }


def write_csv(path: Path, fields: list[str], rows: list[dict[str, Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def summarize(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for run in runs:
        groups[(str(run["label"]), str(run["workload"]))].append(run)
    rows = []
    for (label, workload), group in sorted(groups.items()):
        row: dict[str, Any] = {"label": label, "workload": workload, "n": len(group)}
        for field in ("http_reqs_rate", "http_req_failed_rate", "latency_p95_ms"):
            values = [float(run[field]) for run in group if run[field] is not None]
            row[f"{field}_mean"] = statistics.fmean(values) if values else ""
            row[f"{field}_median"] = statistics.median(values) if values else ""
            row[f"{field}_stdev"] = statistics.stdev(values) if len(values) > 1 else ""
            row[f"{field}_min"] = min(values) if values else ""
            row[f"{field}_max"] = max(values) if values else ""
        rows.append(row)
    return rows


def latency_svg(runs: list[dict[str, Any]], path: Path) -> None:
    points = [r for r in runs if r["latency_p95_ms"] is not None]
    if not points:
        return
    groups: dict[str, list[float]] = defaultdict(list)
    for run in points:
        groups[f'{run["workload"]} / {run["label"]}'].append(float(run["latency_p95_ms"]))
    labels = sorted(groups)
    width, row_h, left, right = 900, 44, 260, 40
    height = 70 + row_h * len(labels)
    max_value = max(max(values) for values in groups.values())
    scale = (width - left - right) / max_value if max_value > 0 else 1.0
    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="white"/>',
        '<text x="20" y="28" font-family="sans-serif" font-size="18">Measured k6 p95 request latency</text>',
        '<text x="20" y="48" font-family="sans-serif" font-size="12">Dots are individual completed runs; bars are arithmetic means.</text>',
    ]
    for index, label in enumerate(labels):
        y = 72 + index * row_h
        values = groups[label]
        mean = statistics.fmean(values)
        lines.append(f'<text x="10" y="{y + 15}" font-family="sans-serif" font-size="12">{html.escape(label)}</text>')
        lines.append(f'<rect x="{left}" y="{y + 3}" width="{mean * scale:.2f}" height="14" fill="#b8c5d6"/>')
        for value in values:
            lines.append(f'<circle cx="{left + value * scale:.2f}" cy="{y + 10}" r="4" fill="#26384a"/>')
        lines.append(f'<text x="{left + mean * scale + 7:.2f}" y="{y + 15}" font-family="sans-serif" font-size="11">{mean:.2f} ms (n={len(values)})</text>')
    lines.append('</svg>')
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-root", type=Path, default=Path("results/raw"))
    parser.add_argument("--output", type=Path, default=Path("results/analysis"))
    args = parser.parse_args()
    if not args.raw_root.is_dir():
        parser.error(f"raw result directory does not exist: {args.raw_root}")
    runs = [run for directory in sorted(args.raw_root.iterdir()) if directory.is_dir() if (run := load_run(directory))]
    if not runs:
        parser.error("no successful measured k6 runs with summary exports were found")
    args.output.mkdir(parents=True, exist_ok=True)
    write_csv(args.output / "runs.csv", RUN_FIELDS, runs)
    grouped = summarize(runs)
    fields = list(grouped[0])
    write_csv(args.output / "group-summary.csv", fields, grouped)
    latency_svg(runs, args.output / "p95-latency.svg")
    print(f"analyzed {len(runs)} measured run(s) into {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
