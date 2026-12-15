"""Turn Phase 1 raw evidence into compact CSVs: runs.csv, windows.csv, monitor.csv, hashes.txt.

Usage: python phase1_summarize.py EVIDENCE_DIR OUT_DIR
"""
import csv
import hashlib
import json
import pathlib
import re
import sys


def read_int(path):
    try:
        text = path.read_text().strip().splitlines()
        return int(text[0]) if text else 0
    except (OSError, ValueError):
        return None


def cpu_busy(prev, cur):
    """Fraction of non-idle jiffies between two /proc/stat 'cpu' lines."""
    a = [int(x) for x in prev.split()[1:]]
    b = [int(x) for x in cur.split()[1:]]
    total = sum(b) - sum(a)
    idle = (b[3] + (b[4] if len(b) > 4 else 0)) - (a[3] + (a[4] if len(a) > 4 else 0))
    return None if total <= 0 else 1 - idle / total


def parse_db(path):
    samples, cur, prev_cpu = [], None, None
    for line in path.read_text().splitlines():
        if re.match(r"\d{4}-\d\d-\d\dT", line):
            cur = {"t": line, "sessions": 0, "active": 0, "db_cpu": None}
        elif line.startswith("cpu ") and cur is not None:
            if prev_cpu:
                cur["db_cpu"] = cpu_busy(prev_cpu, line)
            prev_cpu = line
        elif line == "END" and cur is not None:
            samples.append(cur)
            cur = None
        elif cur is not None and line.count("|") == 2:
            _, state, n = line.split("|")
            cur["sessions"] += int(n)
            if state == "active":
                cur["active"] += int(n)
    return samples


def parse_k8s(path):
    samples, cur = [], None
    for line in path.read_text().splitlines():
        if re.match(r"\d{4}-\d\d-\d\dT", line):
            cur = {"t": line, "ready": 0, "app_cpu_m": 0, "pods": {}}
        elif line == "END" and cur is not None:
            samples.append(cur)
            cur = None
        elif cur is not None:
            p = line.split()
            if line.startswith("pod/app-") and len(p) > 2 and p[1] == "1/1" and p[2] == "Running":
                cur["ready"] += 1
            elif p and p[0].startswith("app-") and len(p) >= 3 and p[1].endswith("m"):
                cur["app_cpu_m"] += int(p[1][:-1])
                cur["pods"][p[0]] = int(p[1][:-1])
    return samples


def main(evidence, out):
    evidence, out = pathlib.Path(evidence), pathlib.Path(out)
    out.mkdir(parents=True, exist_ok=True)
    runs, windows, monitor, pods = [], [], [], []
    for f in sorted(evidence.glob("*.json")):
        name = f.stem
        if name in ("phase1-design", "phase1-progress") or not re.match(r"^[A-Z]\d-", name):
            continue
        group, treatment = name.split("-", 1)
        doc = json.loads(f.read_text())
        if not isinstance(doc, dict) or "metrics" not in doc:
            continue
        m = doc["metrics"]
        get = lambda n, k: m.get(n, {}).get(k)
        it, dr = get("iterations", "count") or 0, get("dropped_iterations", "count") or 0
        before = read_int(evidence / f"{name}-pglog-before.txt")
        after = read_int(evidence / f"{name}-pglog-after.txt")
        db = parse_db(evidence / f"{name}-db.txt") if (evidence / f"{name}-db.txt").exists() else []
        k8 = parse_k8s(evidence / f"{name}-k8s.txt") if (evidence / f"{name}-k8s.txt").exists() else []
        cpus = [s["db_cpu"] for s in db if s["db_cpu"] is not None]
        # Per-pod CPU imbalance while the deployment is busy (total app CPU >= half its peak).
        peak_total = max((s["app_cpu_m"] for s in k8), default=0)
        ratios = []
        for s in k8:
            vals = sorted(s["pods"].values())
            if peak_total and s["app_cpu_m"] >= peak_total / 2 and len(vals) >= 3:
                med = vals[len(vals) // 2]
                ratios.append(vals[-1] / med if med else None)
        ratios = [r for r in ratios if r is not None]
        runs.append({
            "group": group, "treatment": treatment,
            # Protocol definition: qualifying request count / scheduled 240 s (k6 counter rate kept for comparison).
            "goodput_rps": (get("good_requests_total", "count") or 0) / 240,
            "goodput_k6_rate": get("good_requests_total", "rate"),
            "goodput_full_rps": None if get("good_full_requests_total", "count") is None else get("good_full_requests_total", "count") / 240,
            "p99_full_ms": get("full_request_ms", "p(99)"),
            "connecting_p99_ms": get("http_req_connecting", "p(99)"),
            "failure_rate": get("http_req_failed", "value"),
            "dropped_fraction": dr / (it + dr) if it + dr else None,
            "p99_all_ms": get("http_req_duration", "p(99)"),
            "p99_success_ms": get("http_req_duration{expected_response:true}", "p(99)"),
            "query_p95_ms": get("db_query_ms", "p(95)"),
            "peak_sessions": max((s["sessions"] for s in db), default=None),
            "peak_active": max((s["active"] for s in db), default=None),
            "peak_ready_pods": max((s["ready"] for s in k8), default=None),
            "db_cpu_mean": sum(cpus) / len(cpus) if cpus else None,
            "db_cpu_max": max(cpus) if cpus else None,
            "pg_slot_errors": None if before is None or after is None else after - before,
            "app_slot_errors": read_int(evidence / f"{name}-applog.txt"),
            "pod_cpu_max_over_median_busy": sorted(ratios)[len(ratios) // 2] if ratios else None,
        })
        for w in range(26):
            tag = "{win:%d}" % w
            windows.append({
                "group": group, "treatment": treatment, "window": w,
                "reqs": get("http_reqs" + tag, "count"),
                "good": get("good_requests_total" + tag, "count"),
                "good_full": get("good_full_requests_total" + tag, "count"),
                "failed_rate": get("http_req_failed" + tag, "rate") if get("http_req_failed" + tag, "rate") is not None else get("http_req_failed" + tag, "value"),
                "p99_ms": get("http_req_duration" + tag, "p(99)"),
            })
        for i, s in enumerate(k8):
            monitor.append({"group": group, "treatment": treatment, "i": i, "source": "k8s", "t": s["t"], "ready_pods": s["ready"], "app_cpu_m": s["app_cpu_m"]})
        for i, s in enumerate(k8):
            for pod, cpu in sorted(s["pods"].items()):
                pods.append({"group": group, "treatment": treatment, "i": i, "pod": pod, "cpu_m": cpu})
        for i, s in enumerate(db):
            monitor.append({"group": group, "treatment": treatment, "i": i, "source": "db", "t": s["t"], "sessions": s["sessions"], "active": s["active"], "db_cpu": s["db_cpu"]})

    def write(name, rows):
        keys = []
        for r in rows:
            keys += [k for k in r if k not in keys]
        with (out / name).open("w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=keys)
            w.writeheader()
            w.writerows(rows)

    write("runs.csv", runs)
    write("windows.csv", windows)
    write("monitor.csv", monitor)
    write("pods.csv", pods)
    with (out / "hashes.txt").open("w") as fh:
        for f in sorted(evidence.iterdir()):
            if f.is_file():
                fh.write(f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}\n")
    print(f"runs={len(runs)} windows={len(windows)} monitor={len(monitor)}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
