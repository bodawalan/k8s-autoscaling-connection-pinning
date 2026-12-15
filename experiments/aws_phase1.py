"""Phase 1 campaigns (see research/phase1-protocol.md): one four-treatment group per deployment.

GROUP is A1..A4 (lag versus capacity) or B1..B4 (connection ceiling).
"""
import json
import os
import pathlib
import yaml
from aws_validate_environment import main as deploy, shell, transfer, OUT, cleanup_research
from aws_calibrate_database import collect

NS = "db-aware-autoscaling"
K = "k3s kubectl -n " + NS
WILLIAMS = [[0, 1, 2, 3], [1, 3, 0, 2], [2, 0, 3, 1], [3, 2, 1, 0]]
# treatment id -> (replicas or None for HPA, pool size, via proxy[, client connection reuse off, HPA floor])
CAMPAIGNS = {
    "A": {"hpa-pool4": (None, 4, False), "static8-pool4": (8, 4, False),
          "static16-pool4": (16, 4, False), "static20-pool4": (20, 4, False)},
    "B": {"static20-pool4": (20, 4, False), "static20-pool6": (20, 6, False),
          "static20-pool10": (20, 10, False), "static20-pool10-proxy": (20, 10, True)},
    # Campaign C (amendment 2): client connection pinning after scale-out.
    "C": {"hpa-pool4": (None, 4, False, False, 2), "hpa-pool4-noreuse": (None, 4, False, True, 2),
          "static8-pool4-noreuse": (8, 4, False, True, None), "hpa-min8-pool4": (None, 4, False, False, 8)},
}
# Campaign D (amendment 4): Campaign C treatments re-measured with full client-observed latency.
CAMPAIGNS["D"] = dict(CAMPAIGNS["C"])
GROUP = os.environ["GROUP"]
CAMPAIGN, INDEX = GROUP[0], int(GROUP[1:])
assert CAMPAIGN in CAMPAIGNS and 1 <= INDEX <= 4
NAMES = list(CAMPAIGNS[CAMPAIGN])
ORDER = [NAMES[i] for i in WILLIAMS[INDEX - 1]]
# Braces make the caller's redirect capture the count whether or not grep matched.
PGLOG = "{ cat /var/log/postgresql/*.log 2>/dev/null | grep -cE 'too many clients|remaining connection slots' || true; }"


def compare(a, d, l, appip, dbip, password):
    transfer(l, "/opt/paper1/phase1.js", pathlib.Path("workloads/k6/phase1.js").read_bytes())
    proxy = [x for x in yaml.safe_load_all(pathlib.Path("k8s/pgbouncer-baseline.yaml").read_text())
             if x and x["metadata"]["name"] in ("pgbouncer", "pgbouncer-config")]
    for x in proxy:
        if x["kind"] == "ConfigMap":
            ini = x["data"]["pgbouncer.ini"].replace("host=postgres", "host=" + dbip)
            assert "max_client_conn = 200" in ini or "max_client_conn=200" in ini, "unexpected pgbouncer config"
            ini = ini.replace("max_client_conn = 200", "max_client_conn = 600").replace("max_client_conn=200", "max_client_conn=600")
            x["data"]["pgbouncer.ini"] = ini + "\nmax_prepared_statements = 100\n"
            x["data"]["userlist.txt"] = '"experiment" "' + password + '"\n'
        if x["kind"] == "Deployment":
            c = x["spec"]["template"]["spec"]["containers"][0]
            c["command"] = ["/usr/bin/pgbouncer"]
            c["args"] = ["/etc/pgbouncer/pgbouncer.ini"]
    transfer(a, "/opt/paper1/proxy.yaml", yaml.safe_dump_all(proxy).encode())
    (OUT / "phase1-design.json").write_text(json.dumps(
        {"group": GROUP, "order": ORDER, "treatments": {k: list(v) for k, v in CAMPAIGNS[CAMPAIGN].items()},
         "rates": [100, 350, 650, 100], "cpu_ms": 4, "pgbouncer_max_client_conn": 600}, indent=2))
    rows = []
    for treatment in ORDER:
        spec = tuple(CAMPAIGNS[CAMPAIGN][treatment]) + (False, 2)
        replicas, pool, via_proxy, no_reuse, hpa_min = spec[:5]
        label = f"{GROUP}-{treatment}"
        shell(a, label + "-reset", f"""
{K} delete hpa app-fixed-pool --ignore-not-found
{K} scale deployment/app --replicas=0
{K} rollout status deployment/app --timeout=180s
{K} delete deployment b5-controller pgbouncer --ignore-not-found
{K} delete service b5-controller pgbouncer --ignore-not-found
{K} set env deployment/app APP_DATABASE_URL- APP_ADMISSION_CONTROLLER_URL- APP_ADMISSION_REQUEST_TIMEOUT_SECONDS-
k3s kubectl apply -f /opt/paper1/b3b-replica-safe.yaml
""", 240)
        shell(d, label + "-seed", "sudo -u postgres psql -v ON_ERROR_STOP=1 -d experiment -c 'TRUNCATE calibration_accounts' -c 'SET ROLE experiment' -f /opt/paper1/schema.sql", 60)
        setup = f'{K} patch configmap app-config --type merge -p \'{{"data":{{"APP_DATABASE_POOL_MAX_SIZE":"{pool}"}}}}\'\n'
        if via_proxy:
            setup += f"""
k3s kubectl apply -f /opt/paper1/proxy.yaml
{K} rollout status deployment/pgbouncer --timeout=120s
{K} set env deployment/app APP_DATABASE_URL='postgresql://experiment:{password}@pgbouncer:5432/experiment'
"""
        start = replicas or hpa_min
        scale = f"""
{K} scale deployment/app --replicas={start}
{K} rollout status deployment/app --timeout=420s
for i in $(seq 1 10); do
 curl -fsS --max-time 5 'http://{appip}:30080/work/calibration?key=1&write=false' >/dev/null
 curl -fsS --max-time 5 'http://{appip}:30080/work/calibration?key=2&write=true' >/dev/null
done
"""
        if replicas is None:
            scale += "k3s kubectl apply -f /opt/paper1/hpa-fixed-pool.yaml\n"
            scale += f"{K} patch hpa app-fixed-pool --type merge -p '{{\"spec\":{{\"minReplicas\":{hpa_min}}}}}'\n"
        shell(a, label + "-setup", setup + scale, 600)
        shell(d, label + "-pglog-before", PGLOG + f" > /opt/paper1/{label}-pglog-before.txt", 30)
        shell(d, label + "-db-monitor", f"""
nohup bash -c 'for i in $(seq 1 140); do date -u +%FT%TZ; head -n 1 /proc/stat; sudo -u postgres psql -At -d experiment -c "SELECT application_name,state,count(*) FROM pg_stat_activity WHERE datname=current_database() AND pid<>pg_backend_pid() GROUP BY 1,2 ORDER BY 1,2"; echo END; sleep 2; done; touch /opt/paper1/{label}-db.done' > /opt/paper1/{label}-db.txt 2>&1 < /dev/null &
""", 30)
        shell(a, label + "-k8s-monitor", f"""
nohup bash -c 'for i in $(seq 1 140); do date -u +%FT%TZ; {K} get hpa,pods --no-headers; {K} top pods --no-headers || true; echo END; sleep 2; done; touch /opt/paper1/{label}-k8s.done' > /opt/paper1/{label}-k8s.txt 2>&1 < /dev/null &
""", 30)
        shell(l, label + "-load", f"""
cd /opt/paper1
(while true; do date -u +%FT%TZ; head -n 1 /proc/stat; grep -E 'MemAvailable|MemTotal' /proc/meminfo; sleep 2; done) > {label}-client.txt &
sampler=$!
trap 'kill "$sampler" 2>/dev/null || true' EXIT
NO_REUSE={1 if no_reuse else 0} BASE_URL=http://{appip}:30080 START_RPS=100 MID_RPS=350 PEAK_RPS=650 CPU_MS=4 PREALLOCATED_VUS=700 MAX_VUS=1500 RAMP1=45s RAMP2=45s HOLD=120s RAMP_DOWN=30s ./k6-v0.57.0-linux-amd64/k6 run --quiet --summary-export={label}.json phase1.js
""", 320)
        for host, kind in [(d, "db"), (a, "k8s")]:
            shell(host, label + "-" + kind + "-monitor-drain", f"for i in $(seq 1 60); do test -f /opt/paper1/{label}-{kind}.done && exit 0; sleep 2; done; exit 1", 150)
        shell(d, label + "-pglog-after", PGLOG + f" > /opt/paper1/{label}-pglog-after.txt", 30)
        shell(a, label + "-applog", f"{K} logs -l app.kubernetes.io/name=db-aware-service --max-log-requests=30 --since=15m 2>/dev/null | grep -ciE 'too many clients|remaining connection slots|TooManyConnections' > /opt/paper1/{label}-applog.txt || true; echo ok", 120)
        for host, suffix in [(l, ".json"), (l, "-client.txt"), (d, "-db.txt"), (a, "-k8s.txt"),
                             (d, "-pglog-before.txt"), (d, "-pglog-after.txt"), (a, "-applog.txt")]:
            collect(host, "/opt/paper1/" + label + suffix, OUT / (label + suffix))
        m = json.loads((OUT / (label + ".json")).read_text())["metrics"]
        iterations = m["iterations"]["count"]
        dropped = m.get("dropped_iterations", {}).get("count", 0)
        row = {"group": GROUP, "treatment": treatment,
               "goodput": m.get("good_requests_total", {}).get("count", 0) / 240,
               "failure_rate": m["http_req_failed"]["value"],
               "dropped_fraction": dropped / (iterations + dropped)}
        rows.append(row)
        (OUT / "phase1-progress.json").write_text(json.dumps(rows, indent=2))
        print("PHASE1_ROW", json.dumps(row), flush=True)
    assert len(rows) == 4
    print("PHASE1_COMPLETE", flush=True)


if __name__ == "__main__":
    try:
        deploy(compare)
    finally:
        cleanup_research()
        print("PHASE1_CLEANUP_COMPLETE", flush=True)
