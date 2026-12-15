"""Disposable three-host smoke validation; not a scientific experiment."""
import base64
import json
import os
import pathlib
import secrets
import subprocess
import time

import boto3
from botocore.exceptions import ClientError
import yaml

REGION = "us-east-1"
# Deployment-specific AWS identifiers come from the environment (see REPRODUCIBILITY.md).
PROJECT = os.environ.get("RESEARCH_PROJECT_TAG", "db-aware-autoscaling-research")
VPC = os.environ["RESEARCH_VPC_ID"]
SUBNET = os.environ["RESEARCH_SUBNET_ID"]
SG = os.environ["RESEARCH_SECURITY_GROUP_ID"]
AMI = os.environ["RESEARCH_AMI_ID"]
RUN = os.environ["GITHUB_RUN_ID"] + "-" + os.environ["GITHUB_RUN_ATTEMPT"]
DEPLOYMENT = RUN + "-b" + os.environ.get("COMPARISON_BLOCK", "0")
EC2 = boto3.client("ec2", region_name=REGION)
SSM = boto3.client("ssm", region_name=REGION)
OUT = pathlib.Path("aws-validation-evidence")
OUT.mkdir(exist_ok=True)
LAUNCHED_IDS = set()

def active(own=False):
    filters = [{"Name":"tag:Project","Values":[PROJECT]},
               {"Name":"vpc-id","Values":[VPC]},
               {"Name":"instance-state-name","Values":["pending","running","stopping","stopped"]}]
    if own:
        filters.append({"Name":"tag:RunId","Values":[RUN]})
    return [i for p in EC2.get_paginator("describe_instances").paginate(Filters=filters)
            for r in p["Reservations"] for i in r["Instances"]]

def launch(role, kind):
    tags = [{"Key":"Project","Value":PROJECT},{"Key":"RunId","Value":RUN},
            {"Key":"Name","Value":"paper1-validation-"+role}]
    result = EC2.run_instances(ImageId=AMI, InstanceType=kind, MinCount=1, MaxCount=1,
        ClientToken="paper1-"+DEPLOYMENT+"-"+role,
        IamInstanceProfile={"Name":os.environ.get("RESEARCH_INSTANCE_PROFILE", "ResearchEC2InstanceRole")},
        NetworkInterfaces=[{"DeviceIndex":0,"SubnetId":SUBNET,"Groups":[SG],
                            "AssociatePublicIpAddress":True,"DeleteOnTermination":True}],
        MetadataOptions={"HttpTokens":"required","HttpEndpoint":"enabled","HttpPutResponseHopLimit":1},
        InstanceInitiatedShutdownBehavior="terminate",
        BlockDeviceMappings=[{"DeviceName":"/dev/sda1","Ebs":{"VolumeSize":30,"VolumeType":"gp3",
                             "Encrypted":True,"DeleteOnTermination":True}}],
        TagSpecifications=[{"ResourceType":t,"Tags":tags} for t in ("instance","volume","network-interface")],
        UserData="#!/bin/bash\nshutdown -h +50\n")
    instance = result["Instances"][0]
    instance_id = instance["InstanceId"]
    LAUNCHED_IDS.add(instance_id)
    (OUT / "launched-instance-ids.json").write_text(json.dumps(sorted(LAUNCHED_IDS)))
    print(role, instance_id, flush=True)
    # RunInstances can return before networking fields are populated.
    deadline = time.monotonic() + 180
    delay = 2
    while time.monotonic() < deadline:
        try:
            response = EC2.describe_instances(InstanceIds=[instance_id])
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "InvalidInstanceID.NotFound":
                raise
            print("INSTANCE_VISIBILITY_RETRY", instance_id, flush=True)
            time.sleep(delay)
            delay = min(delay * 2, 15)
            continue
        records = [i for r in response["Reservations"] for i in r["Instances"]]
        if records:
            current = records[0]
            state = current["State"]["Name"]
            if state not in ("pending", "running"):
                raise RuntimeError(f"{role}: unexpected instance state {state}")
            if current.get("PrivateIpAddress") and current.get("VpcId") == VPC:
                return current
        time.sleep(delay)
        delay = min(delay * 2, 15)
    raise RuntimeError(f"{role}: instance visibility/private IP timeout")

def cleanup_research():
    # Only terminate IDs returned by our own launch calls or matching this run's tags.
    # Track explicit IDs even if EC2 tag-filtered discovery is temporarily stale.
    known = set(LAUNCHED_IDS)
    done = set()
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        known.update(i["InstanceId"] for i in active(own=True))
        for iid in sorted(known - done):
            try:
                response = EC2.describe_instances(InstanceIds=[iid])
                records = [i for r in response["Reservations"] for i in r["Instances"]]
                if records and records[0]["State"]["Name"] == "terminated":
                    done.add(iid)
                elif records:
                    EC2.terminate_instances(InstanceIds=[iid])
            except ClientError as exc:
                if exc.response["Error"]["Code"] != "InvalidInstanceID.NotFound":
                    raise
        if known == done and not active(own=True):
            print("RESEARCH_TERMINATION_VERIFIED", sorted(done), flush=True)
            return
        time.sleep(10)
    raise RuntimeError(f"Cleanup not verified for {sorted(known-done)}; AWS watchdog remains active")

def online(ids):
    deadline = time.monotonic()+480
    while time.monotonic()<deadline:
        result=SSM.describe_instance_information(Filters=[{"Key":"InstanceIds","Values":ids}])
        if {i["InstanceId"] for i in result["InstanceInformationList"] if i["PingStatus"]=="Online"}==set(ids):
            return
        time.sleep(10)
    raise RuntimeError("SSM registration timeout")

def shell(host, label, script, timeout=600):
    command=SSM.send_command(InstanceIds=[host],DocumentName="AWS-RunShellScript",
        TimeoutSeconds=60,Parameters={"commands":["#!/bin/bash\nset -euo pipefail\n"+script],
                                     "executionTimeout":[str(timeout)]})["Command"]["CommandId"]
    deadline=time.monotonic()+timeout+75
    while time.monotonic()<deadline:
        try:
            result=SSM.get_command_invocation(CommandId=command,InstanceId=host)
        except SSM.exceptions.InvocationDoesNotExist:
            time.sleep(3)
            continue
        if result["Status"] in ("Success","Cancelled","TimedOut","Failed","Cancelling"):
            # Never echo scripts or secret-bearing command parameters.
            (OUT/(label+".json")).write_text(json.dumps({k:result.get(k) for k in
                ("Status","StatusDetails","ResponseCode","CommandId","InstanceId","StandardOutputContent","StandardErrorContent")},indent=2))
            print(label, result["Status"], result.get("StatusDetails"), "response", result.get("ResponseCode"), flush=True)
            if result["Status"]!="Success":
                states = EC2.describe_instances(InstanceIds=[host])
                snapshot = [{"id": i["InstanceId"], "state": i["State"]["Name"], "reason": i.get("StateReason")} for r in states["Reservations"] for i in r["Instances"]]
                (OUT/(label+"-instance-state.json")).write_text(json.dumps(snapshot, indent=2))
                print("FAILED_HOST_STATE", json.dumps(snapshot), flush=True)
                raise RuntimeError(label+" failed; inspect evidence")
            return
        time.sleep(5)
    raise RuntimeError(label+" polling timeout")

def transfer(host, path, data):
    # Use small commands below SSM parameter limits. No GitHub credentials on EC2.
    shell(host,"transfer-init-"+path.split("/")[-1],"install -d /opt/paper1; : > "+path+".b64")
    encoded=base64.b64encode(data).decode()
    for offset in range(0,len(encoded),10000):
        shell(host,"transfer-"+path.split("/")[-1]+"-"+str(offset),
              "printf '%s' '"+encoded[offset:offset+10000]+"' >> "+path+".b64",60)
    shell(host,"transfer-finish-"+path.split("/")[-1],
          "base64 -d "+path+".b64 > "+path+"; rm "+path+".b64")

def main(after_validation=None):
    assert boto3.client("sts").get_caller_identity()["Account"]==os.environ["AWS_ACCOUNT_ID"]
    if active():
        raise RuntimeError("Existing research instances: refusing duplicate launch")
    app=launch("app","c6i.2xlarge")
    db=launch("db","m6i.large")
    load=launch("load","c6i.large")
    ids=[x["InstanceId"] for x in (app,db,load)]
    (OUT/"instances.json").write_text(json.dumps([{"id":x["InstanceId"],"type":x["InstanceType"],
        "private_ip":x["PrivateIpAddress"]} for x in (app,db,load)],indent=2))
    online(ids)
    a,d,l=ids
    password=secrets.token_hex(24)
    print("::add-mask::"+password,flush=True)
    dbip=db["PrivateIpAddress"]
    appip=app["PrivateIpAddress"]
    schema=pathlib.Path("experiments/sql/calibration_schema.sql").read_bytes()
    transfer(d,"/opt/paper1/schema.sql",schema)
    shell(d,"postgres-setup",f"""
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq postgresql-16
sudo -u postgres psql -v ON_ERROR_STOP=1 -c "CREATE ROLE experiment LOGIN PASSWORD '{password}'"
sudo -u postgres createdb -O experiment experiment
sudo -u postgres psql -v ON_ERROR_STOP=1 -c "ALTER SYSTEM SET listen_addresses = '{dbip},localhost'"
sudo -u postgres psql -v ON_ERROR_STOP=1 -c "ALTER SYSTEM SET max_connections = '100'"
printf '%s\\n' 'host experiment experiment {appip}/32 scram-sha-256' >> /etc/postgresql/16/main/pg_hba.conf
# Pods are normally masqueraded by K3s; only the app host private IP is allowed.
systemctl restart postgresql
sudo -u postgres psql -v ON_ERROR_STOP=1 -d experiment -c 'SET ROLE experiment' -f /opt/paper1/schema.sql
sudo -u postgres psql -d experiment -c 'SELECT count(*) FROM calibration_accounts'
sudo -u postgres psql -c 'SHOW max_connections'
sudo -u postgres psql -c 'SELECT version()'
""")
    source=subprocess.check_output(["git","archive","--format=tar.gz","HEAD","Dockerfile","pyproject.toml","README.md","src","experiments"])
    transfer(a,"/opt/paper1/source.tgz",source)
    # Match the successful comparison block rather than follow moving package versions.
    transfer(a,"/opt/paper1/block1-constraints.txt","annotated-doc==0.0.7\nannotated-types==0.8.0\nanyio==4.16.0\nasyncpg==0.32.0\ncertifi==2026.11.20\ncffi==2.1.1\ncharset_normalizer==3.5.3\nclick==8.5.1\ncryptography==51.0.0\ndurationpy==0.12\nfastapi==0.165.0\ngoogle-auth==2.63.2\nh11==0.16.0\nhttpcore==1.0.9\nhttptools==0.9.0\nhttpx==0.29.0\nidna==3.20\nkubernetes==31.0.0\noauthlib==4.0.1\nopentelemetry-api==1.45.3\nprometheus-client==0.26.0\npyasn1==0.6.5\npyasn1-modules==0.4.2\npycparser==3.12\npydantic==2.14.4\npydantic-core==2.50.5\npydantic-settings==2.16.3\npython-dateutil==4.0.0\npython-dotenv==1.2.4\npyyaml==6.0.4\nrequests==2.34.2\nrequests-oauthlib==2.0.0\nsix==1.17.0\nstarlette==1.10.0\ntyping-extensions==4.16.0\ntyping-inspection==0.4.5\ntzdata==2026.6\nurllib3==2.8.0\nuvicorn==0.55.0\nuvloop==0.23.0\nwatchfiles==1.3.0\nwebsocket-client==1.9.2\nwebsockets==17.4\n".encode())
    docs=list(yaml.safe_load_all(pathlib.Path("k8s/base.yaml").read_text()))
    docs=[x for x in docs if x and not (x.get("kind") in ("StatefulSet","Service") and x["metadata"]["name"]=="postgres")]
    docs=[x for x in docs if x.get("kind")!="Secret"]
    for x in docs:
        if x.get("kind")=="Service" and x["metadata"]["name"]=="app":
            x["spec"]["type"]="NodePort"
            x["spec"]["ports"][0]["nodePort"]=30080
    transfer(a,"/opt/paper1/base.yaml",yaml.safe_dump_all(docs).encode())
    for name in ("b3b-replica-safe.yaml","hpa-fixed-pool.yaml"):
        transfer(a,"/opt/paper1/"+name,pathlib.Path("k8s",name).read_bytes())
    shell(a,"k3s-setup",f"""
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq docker.io curl
curl -fsSL --retry 3 https://get.k3s.io -o /opt/paper1/install-k3s.sh
INSTALL_K3S_VERSION='v1.37.2+k3s1' sh /opt/paper1/install-k3s.sh server --disable traefik --disable servicelb --node-ip {appip} --flannel-iface "$(ip route show default | awk '{{print $5; exit}}')"
# The API can be reachable before the kubelet creates a Node object.
registered=false
for i in $(seq 1 60); do
  if k3s kubectl get nodes -o name 2>/dev/null | grep -q '^node/'; then
    registered=true
    break
  fi
  sleep 3
done
if [ "$registered" != true ]; then
  systemctl status k3s --no-pager || true
  journalctl -u k3s -n 60 --no-pager || true
  exit 1
fi
k3s kubectl wait --for=condition=Ready node --all --timeout=180s
k3s kubectl get nodes -o wide
cd /opt/paper1
tar -xzf source.tgz
sed -i 's|^FROM python:3.12-slim$|FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016|' Dockerfile
sed -i '/^RUN pip install/i COPY block1-constraints.txt /tmp/block1-constraints.txt' Dockerfile
sed -i 's|RUN pip install --no-cache-dir .|RUN pip install --no-cache-dir -c /tmp/block1-constraints.txt .|' Dockerfile
docker build -t k8s-db-aware-autoscaling:latest .
docker save k8s-db-aware-autoscaling:latest | k3s ctr images import -
k3s kubectl create namespace db-aware-autoscaling
k3s kubectl -n db-aware-autoscaling create secret generic app-secrets --from-literal=APP_DATABASE_URL='postgresql://experiment:{password}@{dbip}:5432/experiment'
k3s kubectl apply -f base.yaml
k3s kubectl apply -f b3b-replica-safe.yaml
k3s kubectl -n db-aware-autoscaling rollout restart deployment/app
k3s kubectl -n db-aware-autoscaling rollout status deployment/app --timeout=180s
k3s kubectl apply -f hpa-fixed-pool.yaml
k3s --version
k3s kubectl get nodes -o wide
k3s kubectl -n db-aware-autoscaling get pods,hpa,svc
for i in $(seq 1 30); do
  if k3s kubectl top nodes && k3s kubectl -n db-aware-autoscaling top pods; then break; fi
  sleep 5
done
k3s kubectl -n db-aware-autoscaling top pods
# Ready pods do not guarantee service routing is programmed yet.
ready=false
for i in $(seq 1 30); do
  if curl -fsS --connect-timeout 2 --max-time 5 http://{appip}:30080/health/db; then
    ready=true
    break
  fi
  sleep 3
done
if [ "$ready" != true ]; then
  k3s kubectl -n db-aware-autoscaling get pods,svc,endpointslices -o wide || true
  k3s kubectl -n kube-system get pods -o wide || true
  ip route || true
  iptables-save 2>/dev/null | grep -E '30080|KUBE-NODEPORT' | head -40 || true
  journalctl -u k3s -n 50 --no-pager || true
  exit 1
fi
""",900)
    transfer(l,"/opt/paper1/db-calibration.js",pathlib.Path("workloads/k6/db-calibration.js").read_bytes())
    shell(l,"load-install","""
cd /opt/paper1
curl -fsSL --retry 3 https://github.com/grafana/k6/releases/download/v0.57.0/k6-v0.57.0-linux-amd64.tar.gz -o k6.tar.gz
tar -xzf k6.tar.gz
./k6-v0.57.0-linux-amd64/k6 version
""",180)
    shell(l,"load-connectivity",f"""
curl -fsS --max-time 15 http://{appip}:30080/health/db
curl -fsS 'http://{appip}:30080/work/calibration?key=1&write=false'
curl -fsS --max-time 15 'http://{appip}:30080/work/calibration?key=2&write=true'
""",90)
    shell(l,"load-smoke",f"""
cd /opt/paper1
cat > smoke.js <<'EOF'
import http from 'k6/http';
import {{ check }} from 'k6';
export const options = {{vus: 2, duration: '15s', thresholds: {{http_req_failed:['rate==0'],checks:['rate==1']}}}};
export default function() {{ check(http.get('http://{appip}:30080/work/calibration?key=1'), {{ok:r=>r.status===200}}); }}
EOF
./k6-v0.57.0-linux-amd64/k6 run --quiet smoke.js
""",180)
    print("THREE_HOST_VALIDATION_OK",flush=True)
    if after_validation is not None:
        after_validation(a,d,l,appip,dbip,password)

if __name__=="__main__":
    try:
        main()
    finally:
        # The Actions always() step repeats this cleanup even if this process fails.
        # Capture state before cleanup, including unexpected watchdog termination.
        observed = EC2.describe_instances(Filters=[{"Name":"tag:Project","Values":[PROJECT]},{"Name":"tag:RunId","Values":[RUN]},{"Name":"vpc-id","Values":[VPC]}])
        snapshot = [{"id":i["InstanceId"],"state":i["State"]["Name"],"reason":i.get("StateReason")} for r in observed["Reservations"] for i in r["Instances"]]
        (OUT/"pre-cleanup-states.json").write_text(json.dumps(snapshot,indent=2))
        print("PRE_CLEANUP_STATES",json.dumps(snapshot),flush=True)
        ids=[i["InstanceId"] for i in active(own=True)]
        if ids:
            EC2.terminate_instances(InstanceIds=ids)
            EC2.get_waiter("instance_terminated").wait(InstanceIds=ids)
        print("VALIDATION_CLEANUP_COMPLETE",flush=True)
