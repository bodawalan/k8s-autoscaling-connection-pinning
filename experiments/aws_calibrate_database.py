"""Dedicated DB calibration on two EC2 hosts; bounded, replicated, counterbalanced."""
import os
import base64
import json
import pathlib
import secrets
import statistics
import sys
from aws_validate_environment import EC2, OUT, active, launch, online, shell, transfer

def collect(host, remote, local):
    # SSM output is capped; retrieve bounded base64 chunks with exact length checks.
    from aws_validate_environment import SSM
    import time
    def read(command):
        cid=SSM.send_command(InstanceIds=[host],DocumentName="AWS-RunShellScript",
            Parameters={"commands":[command],"executionTimeout":["60"]})["Command"]["CommandId"]
        for _ in range(40):
            try:
                r=SSM.get_command_invocation(CommandId=cid,InstanceId=host)
            except SSM.exceptions.InvocationDoesNotExist:
                time.sleep(2)
                continue
            if r["Status"]=="Success":
                return r["StandardOutputContent"].strip()
            if r["Status"] in ("Failed","Cancelled","TimedOut"):
                raise RuntimeError("Evidence retrieval failed")
            time.sleep(2)
        raise RuntimeError("Evidence retrieval timeout")
    import gzip
    import hashlib
    import shlex
    # Snapshot once: even a still-running monitor cannot change this compressed file.
    q=shlex.quote(remote)
    snapshot=shlex.quote(remote+".transfer.gz")
    meta=read(f"gzip -n -c {q} > {snapshot} && wc -c < {snapshot} && sha256sum {snapshot}")
    lines=meta.splitlines()
    size=int(lines[0])
    expected=lines[1].split()[0]
    if not 0<size<5000000:
        raise RuntimeError("Unexpected compressed evidence size")
    data=bytearray()
    chunk=6000
    for offset in range(0,size,chunk):
        want=min(chunk,size-offset)
        for attempt in range(3):
            part=base64.b64decode(read(f"dd if={snapshot} bs=1 skip={offset} count={want} status=none | base64 -w0"),validate=True)
            if len(part)==want:
                break
            time.sleep(2)
        else:
            raise RuntimeError(f"Truncated evidence {local.name} at {offset}: {len(part)} != {want}")
        data.extend(part)
    if hashlib.sha256(data).hexdigest()!=expected:
        raise RuntimeError(f"Checksum mismatch: {local.name}")
    local.write_bytes(gzip.decompress(data))
    print("EVIDENCE_VERIFIED",local.name,size,expected,flush=True)

def main():
    import boto3
    assert boto3.client("sts").get_caller_identity()["Account"]==os.environ["AWS_ACCOUNT_ID"]
    if active():
        raise RuntimeError("Existing research instances: refusing duplicate launch")
    db=launch("calibration-db","m6i.large")
    load=launch("calibration-client","c6i.large")
    d,l=db["InstanceId"],load["InstanceId"]
    online([d,l])
    password=secrets.token_hex(24)
    print("::add-mask::"+password,flush=True)
    dbip,lip=db["PrivateIpAddress"],load["PrivateIpAddress"]
    transfer(d,"/opt/paper1/schema.sql",pathlib.Path("experiments/sql/calibration_schema.sql").read_bytes())
    shell(d,"calibration-db-setup",f"""
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq postgresql-16
sudo -u postgres psql -v ON_ERROR_STOP=1 -c "CREATE ROLE experiment LOGIN PASSWORD '{password}'"
sudo -u postgres createdb -O experiment experiment
sudo -u postgres psql -v ON_ERROR_STOP=1 -c "ALTER SYSTEM SET listen_addresses = '{dbip},localhost'"
sudo -u postgres psql -v ON_ERROR_STOP=1 -c "ALTER SYSTEM SET max_connections = '100'"
printf '%s\\n' 'host experiment experiment {lip}/32 scram-sha-256' >> /etc/postgresql/16/main/pg_hba.conf
systemctl restart postgresql
sudo -u postgres psql -v ON_ERROR_STOP=1 -d experiment -c 'SET ROLE experiment' -f /opt/paper1/schema.sql
sudo -u postgres psql -d experiment -c 'SELECT count(*) FROM calibration_accounts'
sudo -u postgres psql -c 'SHOW max_connections'
sudo -u postgres psql -c 'SELECT version()'
lscpu
""")
    transfer(l,"/opt/paper1/bench.py",pathlib.Path("experiments/run_direct_db_saturation.py").read_bytes())
    shell(l,"calibration-client-setup","""
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3-venv sysstat
python3 -m venv /opt/paper1/venv
/opt/paper1/venv/bin/pip install asyncpg==0.30.0
lscpu
""")
    orders=["1,2,3,4,6,8,12,16,24,32","32,24,16,12,8,6,4,3,2,1","6,16,2,24,4,32,1,12,3,8"]
    results=[]
    for i,order in enumerate(orders,1):
        # Reset the same initial data at the beginning of each block.
        shell(d,f"reset-{i}","sudo -u postgres psql -v ON_ERROR_STOP=1 -d experiment -c 'TRUNCATE calibration_accounts' -c 'SET ROLE experiment' -f /opt/paper1/schema.sql")
        remote=f"/opt/paper1/block-{i}.json"
        shell(l,f"calibration-block-{i}",f"""
cd /opt/paper1
mpstat 1 > /opt/paper1/client-cpu-{i}.txt &
sampler=$!
trap 'kill "$sampler" 2>/dev/null || true' EXIT
/opt/paper1/venv/bin/python bench.py --dsn 'postgresql://experiment:{password}@{dbip}:5432/experiment' --concurrency {order} --warmup-seconds 5 --measure-seconds 25 --between-stage-seconds 3 --output {remote}
""",480)
        local=OUT/f"block-{i}.json"
        collect(l,remote,local)
        collect(l,f"/opt/paper1/client-cpu-{i}.txt",OUT/f"client-cpu-{i}.txt")
        result=json.loads(local.read_text())
        if len(result["stages"])!=10:
            raise RuntimeError("Incomplete block")
        results.extend(result["stages"])
    table=[]
    for c in sorted({s["concurrency"] for s in results}):
        rows=[s for s in results if s["concurrency"]==c]
        table.append({"concurrency":c,"n":len(rows),"median_tps":statistics.median(s["throughput_ops_per_second"] for s in rows),"median_p95_ms":statistics.median(s["latency"]["p95_ms"] for s in rows),"median_p99_ms":statistics.median(s["latency"]["p99_ms"] for s in rows),"max_failure_rate":max(s["failure_rate"] for s in rows)})
    peak=max(s["median_tps"] for s in table)
    candidates=[s["concurrency"] for s in table if s["median_tps"]>=.95*peak and s["max_failure_rate"]<=.01 and s["n"]==3]
    summary={"rows":table,"provisional_knee":min(candidates) if candidates else None,"rule":"smallest concurrency reaching 95% of observed peak median TPS; every repetition <=1% failure; three blocks"}
    (OUT/"calibration-summary.json").write_text(json.dumps(summary,indent=2))
    print("CALIBRATION_SUMMARY",json.dumps(summary),flush=True)

if __name__=="__main__":
    try:
        main()
    finally:
        ids=[i["InstanceId"] for i in active(own=True)]
        if ids:
            EC2.terminate_instances(InstanceIds=ids)
            EC2.get_waiter("instance_terminated").wait(InstanceIds=ids)
        print("CALIBRATION_CLEANUP_COMPLETE",flush=True)
