"""Predeclared final stress validation: three independent four-treatment blocks."""
import json
import os
import pathlib
import statistics
import yaml
from aws_validate_environment import main as deploy, shell, transfer, active, EC2, OUT, cleanup_research
from aws_calibrate_database import collect

NS="db-aware-autoscaling"
K="k3s kubectl -n "+NS
ORDERS=[["b3","b3b","unlimited","proxy"],
        ["proxy","unlimited","b3b","b3"],
        ["b3b","proxy","b3","unlimited"]]

def compare(a,d,l,appip,dbip,password):
    # Reuse the exact validated application and database setup.
    transfer(l,"/opt/paper1/baseline.js",pathlib.Path("workloads/k6/baseline-pilot.js").read_bytes())
    docs=list(yaml.safe_load_all(pathlib.Path("k8s/b5-adaptive-v2.yaml").read_text()))
    controller=[x for x in docs if x and x["kind"]!="ConfigMap"]
    for x in controller:
        if x["kind"]=="Deployment":
            c=x["spec"]["template"]["spec"]["containers"][0]
            c["env"]=[e for e in c["env"] if e["name"]!="B5_DATABASE_URL"]
            c["env"].append({"name":"B5_DATABASE_URL","valueFrom":{"secretKeyRef":{"name":"app-secrets","key":"APP_DATABASE_URL"}}})
    transfer(a,"/opt/paper1/controller.yaml",yaml.safe_dump_all(controller).encode())
    proxy=[x for x in yaml.safe_load_all(pathlib.Path("k8s/pgbouncer-baseline.yaml").read_text()) if x and x["metadata"]["name"] in ("pgbouncer","pgbouncer-config")]
    for x in proxy:
        if x["kind"]=="ConfigMap":
            x["data"]["pgbouncer.ini"]=x["data"]["pgbouncer.ini"].replace("host=postgres","host="+dbip)+"\nmax_prepared_statements = 100\n"
            x["data"]["userlist.txt"]='"experiment" "'+password+'"\n'
        if x["kind"]=="Deployment":
            c=x["spec"]["template"]["spec"]["containers"][0]
            c["command"]=["/usr/bin/pgbouncer"]
            c["args"]=["/etc/pgbouncer/pgbouncer.ini"]
    transfer(a,"/opt/paper1/proxy.yaml",yaml.safe_dump_all(proxy).encode())
    rows=[]
    (OUT/"comparison-design.json").write_text(json.dumps({"orders":ORDERS,"duration_seconds":240,"rates":[100,350,650,100],"cpu_ms":4,"calibration_reference":3,"query_p95_reference_ms":3.35},indent=2))
    selected_block=int(os.environ['COMPARISON_BLOCK'])
    assert selected_block in (1,2,3)
    for block,order in [(selected_block,ORDERS[selected_block-1])]:
        for treatment in order:
            label=f"b{block}-{treatment}"
            shell(a,label+"-reset",f"""
{K} delete hpa app-fixed-pool --ignore-not-found
{K} scale deployment/app --replicas=0
{K} rollout status deployment/app --timeout=120s
{K} delete deployment b5-controller pgbouncer --ignore-not-found
{K} delete service b5-controller pgbouncer --ignore-not-found
{K} set env deployment/app APP_DATABASE_URL- APP_ADMISSION_CONTROLLER_URL- APP_ADMISSION_REQUEST_TIMEOUT_SECONDS-
k3s kubectl apply -f /opt/paper1/b3b-replica-safe.yaml
""",180)
            shell(d,label+"-seed","sudo -u postgres psql -v ON_ERROR_STOP=1 -d experiment -c 'TRUNCATE calibration_accounts' -c 'SET ROLE experiment' -f /opt/paper1/schema.sql",60)
            setup=""
            if treatment=="b3":
                setup=f'{K} patch configmap app-config --type merge -p \'{{"data":{{"APP_DATABASE_POOL_MAX_SIZE":"10"}}}}\'\n'
            elif treatment in ("gate3","gate80","unlimited","adaptive"):
                gate={"gate3":3,"gate80":80,"unlimited":1000000,"adaptive":8}[treatment]
                minimum=1 if treatment=="adaptive" else gate
                setup=f"""
k3s kubectl apply -f /opt/paper1/controller.yaml
{K} set env deployment/b5-controller B5_GATE_MIN={minimum} B5_GATE_MAX={gate} B5_INITIAL_GATE={gate} B5_USEFUL_CONCURRENCY=3 B5_QUERY_BASELINE_P95_MS=3.35
{K} rollout status deployment/b5-controller --timeout=120s
{K} set env deployment/app APP_ADMISSION_CONTROLLER_URL=http://b5-controller:9000 APP_ADMISSION_REQUEST_TIMEOUT_SECONDS=2
"""
            elif treatment=="proxy":
                setup=f"""
k3s kubectl apply -f /opt/paper1/proxy.yaml
{K} rollout status deployment/pgbouncer --timeout=120s
{K} set env deployment/app APP_DATABASE_URL='postgresql://experiment:{password}@pgbouncer:5432/experiment'
"""
            shell(a,label+"-setup",setup+f"""
{K} scale deployment/app --replicas=2
{K} rollout status deployment/app --timeout=120s
for i in $(seq 1 10); do
 curl -fsS --max-time 5 'http://{appip}:30080/work/calibration?key=1&write=false' >/dev/null
 curl -fsS --max-time 5 'http://{appip}:30080/work/calibration?key=2&write=true' >/dev/null
done
k3s kubectl apply -f /opt/paper1/hpa-fixed-pool.yaml
""",240)
            # Sample database sessions and Kubernetes replica state independently during load.
            shell(d,label+"-db-monitor",f"""
nohup bash -c 'for i in $(seq 1 140); do date -u +%FT%TZ; sudo -u postgres psql -At -d experiment -c "SELECT application_name,state,count(*) FROM pg_stat_activity WHERE datname=current_database() AND pid<>pg_backend_pid() GROUP BY 1,2 ORDER BY 1,2"; sleep 2; done; touch /opt/paper1/{label}-db.done' > /opt/paper1/{label}-db.txt 2>&1 < /dev/null &
""",30)
            shell(a,label+"-k8s-monitor",f"""
nohup bash -c 'for i in $(seq 1 140); do date -u +%FT%TZ; {K} get hpa,pods --no-headers; {K} top pods --no-headers || true; sleep 2; done; touch /opt/paper1/{label}-k8s.done' > /opt/paper1/{label}-k8s.txt 2>&1 < /dev/null &
""",30)
            shell(l,label+"-load",f"""
cd /opt/paper1
export DEBIAN_FRONTEND=noninteractive
# /proc-based resource sampling avoids changing the benchmark package set.
(while true; do date -u +%FT%TZ; head -n 1 /proc/stat; grep -E 'MemAvailable|MemTotal' /proc/meminfo; sleep 2; done) > {label}-client.txt &
sampler=$!
trap 'kill "$sampler" 2>/dev/null || true' EXIT
BASE_URL=http://{appip}:30080 START_RPS=100 MID_RPS=350 PEAK_RPS=650 CPU_MS=4 PREALLOCATED_VUS=700 MAX_VUS=1500 RAMP1=45s RAMP2=45s HOLD=120s RAMP_DOWN=30s ./k6-v0.57.0-linux-amd64/k6 run --quiet --summary-export={label}.json baseline.js
""",320)
            # Let bounded monitoring finish before retrieving immutable files.
            for host,kind in [(d,"db"),(a,"k8s")]:
                shell(host,label+"-"+kind+"-monitor-drain",f"for i in $(seq 1 60); do test -f /opt/paper1/{label}-{kind}.done && exit 0; sleep 2; done; exit 1",150)
            # Retrieve the primary benchmark before other evidence, so a monitor failure cannot erase it.
            for host,suffix in [(l,".json"),(l,"-client.txt"),(d,"-db.txt"),(a,"-k8s.txt")]:
                collect(host,"/opt/paper1/"+label+suffix,OUT/(label+suffix))
            if treatment in ("gate3","gate80","unlimited","adaptive"):
                shell(a,label+"-history",f"{K} logs deployment/b5-controller | grep 'B5_DECISION ' > /opt/paper1/{label}-controller.txt",60)
                collect(a,"/opt/paper1/"+label+"-controller.txt",OUT/(label+"-controller.txt"))
            m=json.loads((OUT/(label+".json")).read_text())["metrics"]
            def metric(n,k):
                return m.get(n,{}).get(k)
            iterations=metric("iterations","count")
            dropped=metric("dropped_iterations","count") or 0
            assert iterations and metric("http_req_failed","value") is not None
            row={"block":block,"treatment":treatment,"goodput":metric("good_requests_total","rate") or 0,
                 "failure_rate":metric("http_req_failed","value"),"dropped_fraction":dropped/(iterations+dropped),
                 "p99_all_ms":metric("http_req_duration","p(99)"),"p99_success_ms":metric("http_req_duration{expected_response:true}","p(99)"),
                 "query_p95_ms":metric("db_query_ms","p(95)"),"admission_p95_ms":metric("admission_wait_ms","p(95)")}
            row["offered_load_valid"] = row["dropped_fraction"] <= 0.01
            rows.append(row)
            (OUT/"comparison-summary.json").write_text(json.dumps(rows,indent=2))
            print("COMPARISON_ROW",json.dumps(row),flush=True)
    assert len(rows)==4
    print("COMPARISON_COMPLETE",flush=True)

if __name__=="__main__":
    try:
        deploy(compare)
    finally:
        cleanup_research()
        print("COMPARISON_CLEANUP_COMPLETE",flush=True)
