"""Run one k6 experiment and preserve raw evidence for later analysis."""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

WORKLOADS = {"steady", "ramp", "burst", "cyclic", "database-slowdown", "b2-pilot", "db-calibration", "baseline-pilot"}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def run_capture(command: list[str]) -> dict[str, Any]:
    completed = subprocess.run(command, text=True, capture_output=True, check=False)
    return {
        "command": command,
        "returncode": completed.returncode,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
    }


def collect_postgres_activity(namespace: str) -> dict[str, Any] | None:
    if not shutil.which("kubectl"):
        return None

    summary_sql = (
        "SELECT count(*) AS total, "
        "count(*) FILTER (WHERE state = 'active') AS active, "
        "count(*) FILTER (WHERE state = 'idle') AS idle "
        "FROM pg_stat_activity "
        "WHERE datname = 'experiment' AND pid <> pg_backend_pid();"
    )
    by_application_sql = (
        "SELECT COALESCE(NULLIF(application_name, ''), '<unset>'), "
        "count(*) AS total, "
        "count(*) FILTER (WHERE state = 'active') AS active, "
        "count(*) FILTER (WHERE state = 'idle') AS idle "
        "FROM pg_stat_activity "
        "WHERE datname = 'experiment' AND pid <> pg_backend_pid() "
        "GROUP BY 1 ORDER BY 1;"
    )
    base = [
        "kubectl",
        "-n",
        namespace,
        "exec",
        "statefulset/postgres",
        "--",
        "psql",
        "-U",
        "postgres",
        "-d",
        "experiment",
        "-At",
        "-F",
        "|",
        "-c",
    ]
    return {
        "summary": run_capture(base + [summary_sql]),
        "by_application": run_capture(base + [by_application_sql]),
    }


def collect_loop(
    output: Path, namespace: str, metrics_url: str | None, interval: float, stop: threading.Event
) -> None:
    samples = output / "samples.jsonl"
    while not stop.is_set():
        sample: dict[str, Any] = {"timestamp": utc_now()}
        if shutil.which("kubectl"):
            sample["kubernetes"] = run_capture(
                ["kubectl", "-n", namespace, "get", "deploy,pods,hpa", "-o", "json"]
            )
            sample["pod_top"] = run_capture(
                ["kubectl", "-n", namespace, "top", "pods", "--no-headers"]
            )
            sample["postgres_activity"] = collect_postgres_activity(namespace)
        if metrics_url:
            try:
                with urllib.request.urlopen(metrics_url, timeout=5) as response:
                    sample["metrics"] = response.read().decode("utf-8")
            except Exception as exc:
                sample["metrics_error"] = repr(exc)
        with samples.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(sample, sort_keys=True) + "\n")
        stop.wait(interval)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workload", choices=sorted(WORKLOADS))
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--namespace", default="db-aware-autoscaling")
    parser.add_argument("--label", default="unlabeled")
    parser.add_argument("--output-root", type=Path, default=Path("results/raw"))
    parser.add_argument("--sample-interval", type=float, default=5.0)
    parser.add_argument("--env", action="append", default=[], metavar="KEY=VALUE")
    parser.add_argument("--metrics-url", default=None)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not shutil.which("k6"):
        print("k6 is required and was not found on PATH", file=sys.stderr)
        return 2
    if args.sample_interval <= 0:
        print("--sample-interval must be positive", file=sys.stderr)
        return 2

    overrides: dict[str, str] = {}
    for item in args.env:
        if "=" not in item:
            print(f"invalid --env value: {item!r}; expected KEY=VALUE", file=sys.stderr)
            return 2
        key, value = item.split("=", 1)
        overrides[key] = value

    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output = args.output_root / f"{run_id}-{args.label}-{args.workload}"
    output.mkdir(parents=True, exist_ok=False)

    workload_name = "b2-pilot.js" if args.workload == "b2-pilot" else f"{args.workload}.js"
    workload_path = Path("workloads/k6") / workload_name
    summary_path = output / "k6-summary.json"
    env = os.environ.copy()
    env.update(overrides)
    env["BASE_URL"] = args.base_url

    metadata = {
        "run_id": run_id,
        "started_at": utc_now(),
        "workload": args.workload,
        "workload_path": str(workload_path),
        "label": args.label,
        "base_url": args.base_url,
        "namespace": args.namespace,
        "environment_overrides": overrides,
        "platform": platform.platform(),
        "python": sys.version,
        "git": run_capture(["git", "rev-parse", "HEAD"]) if shutil.which("git") else None,
        "k6_version": run_capture(["k6", "version"]),
        "kubectl_version": (
            run_capture(["kubectl", "version", "--client", "-o", "json"])
            if shutil.which("kubectl")
            else None
        ),
    }
    (output / "metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")

    stop = threading.Event()
    collector = threading.Thread(
        target=collect_loop,
        args=(output, args.namespace, args.metrics_url, args.sample_interval, stop),
        daemon=True,
    )
    collector.start()
    command = ["k6", "run", "--summary-export", str(summary_path), str(workload_path)]
    started = time.monotonic()
    completed = subprocess.run(command, text=True, capture_output=True, env=env, check=False)
    elapsed = time.monotonic() - started
    stop.set()
    collector.join(timeout=args.sample_interval + 1)

    (output / "k6.stdout.log").write_text(completed.stdout, encoding="utf-8")
    (output / "k6.stderr.log").write_text(completed.stderr, encoding="utf-8")
    metadata.update(
        {
            "finished_at": utc_now(),
            "elapsed_seconds": elapsed,
            "k6_returncode": completed.returncode,
            "artifacts": ["k6-summary.json", "k6.stdout.log", "k6.stderr.log", "samples.jsonl"],
        }
    )
    (output / "metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    print(output)
    return completed.returncode


if __name__ == "__main__":
    raise SystemExit(main())
