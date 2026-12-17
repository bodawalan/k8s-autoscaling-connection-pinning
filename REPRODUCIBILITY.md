# Reproducibility protocol

This document defines the minimum protocol for producing evidence from this repository. It is procedural; results are in `paper/` and `research/phase1-results.md`.

The campaigns reported in the paper were run on AWS with `experiments/aws_phase1.py` through `.github/workflows/aws-phase1.yml` (see the last section). The general protocol below also applies to local clusters run with `experiments/run_experiment.py`.

## 1. Record the immutable inputs

Before a run, record the Git revision and keep the working tree clean. The experiment runner stores the detected revision in `metadata.json`; use a commit SHA, rather than a moving branch name, when reporting an experiment.

Record the environment that is not fully described by this repository alongside the experiment artifacts:

- Kubernetes distribution and version, node count, node instance/VM type, CPU architecture, and node CPU/memory capacity.
- PostgreSQL image/version and storage class or storage implementation.
- k6 version and the machine/location from which load is generated.
- `kubectl` version and cluster context used by the collector.
- Any resource quotas, limit ranges, admission policies, service-mesh components, or other cluster-level controls that can affect scheduling or traffic.

Do not treat two runs as equivalent when these inputs differ unless that difference is an explicit experimental factor.

## 2. Build one application revision

Build the application image from the recorded Git SHA and give it an immutable tag (for example, the short Git SHA). Use that exact image for every configuration compared within an experiment batch. Do not compare configurations built from different application revisions unless code revision is itself the treatment.

The repository requires Python 3.12+. Development dependencies are declared in `pyproject.toml`.

Before collecting measurements, run the practical local checks available in the environment:

```bash
python -m compileall src experiments analysis
pytest
ruff check .
```

If a check cannot be run, record that fact with the run notes rather than describing it as passing.

## 3. Deploy and verify the selected configuration

Apply `k8s/base.yaml` first, then only the manifests required for the configuration being measured. Keep configuration labels stable across repetitions; the analysis groups results by workload and label.

Examples of repository-defined comparison paths include the fixed-pool HPA manifest and the PgBouncer baseline. Do not run mutually exclusive comparison configurations against the same traffic endpoint unless the experiment explicitly calls for that topology.

Before load generation, verify that:

```bash
kubectl get pods -n db-aware-autoscaling
kubectl get deployments -n db-aware-autoscaling
kubectl get hpa -n db-aware-autoscaling
```

reports the expected objects and that the application readiness endpoint succeeds. Save or describe any manual configuration changes that are not represented by committed manifests.

## 4. Stabilize between trials

Use the same warm-up and reset procedure for every configuration in a comparison. At minimum, wait for deployments to become ready and for autoscaling activity from a previous trial to settle before beginning the next measured run.

Database state must also be comparable between trials. If a workload later introduces writes or seeded data, document and automate its reset procedure before using those measurements in a paper.

Randomize or counterbalance configuration order when practical so that cluster warming, background load, or time-of-run effects do not systematically favor one configuration.

## 5. Execute measured workloads

Run one workload at a time through `experiments/run_experiment.py`. Keep all workload controls explicit so `metadata.json` captures the intended treatment. For example:

```bash
python experiments/run_experiment.py steady \
  --label hpa-fixed-pool \
  --base-url http://localhost:8000 \
  --metrics-url http://localhost:8000/metrics \
  --env VUS=20 \
  --env DURATION=5m
```

Repeat the same workload/configuration combination enough times to characterize run-to-run variation before making comparative claims. The analysis code intentionally leaves sample standard deviation blank for a single observation and does not manufacture confidence intervals or significance tests.

The `database-slowdown` workload is not, by itself, a fault injector. Do not label a run as a database-slowdown treatment until a concrete slowdown mechanism, onset time, duration, recovery procedure, and verification signal have been implemented and recorded.

## 6. Preserve raw evidence

Treat each timestamped directory under `results/raw/` as immutable evidence. Do not hand-edit `metadata.json`, the k6 summary, logs, or collected samples after a run. If a run is invalid, retain it when feasible and document why it was excluded; perform a new run instead of repairing measurements by hand.

Archive raw artifacts before generating paper tables. A publication artifact should include, or provide durable access to, the exact raw runs used for every reported result.

Do not commit large generated result sets to the source repository by default. Store them in the publication artifact or another versioned archival location and identify them by immutable version/checksum.

## 7. Generate derived outputs

Analysis must be reproducible from raw artifacts:

```bash
python analysis/analyze_results.py \
  --raw-root results/raw \
  --output results/analysis
```

The current analysis accepts only successful measured runs according to its documented rules and generates `runs.csv`, `group-summary.csv`, and `p95-latency.svg`. Derived files may be regenerated; raw inputs must not be altered to obtain a desired figure.

Before citing a result, trace the plotted/table value back to the corresponding raw run directories and confirm that configuration labels, workload parameters, Git revisions, and environment notes match the intended comparison.

## 8. Minimum publication checklist

A result is not reproducible from this repository alone unless the accompanying artifact identifies all of the following:

- exact repository commit SHA;
- immutable container image identifiers;
- Kubernetes, PostgreSQL, k6, and relevant client/tool versions;
- cluster/node and storage characteristics;
- manifests and configuration used for each treatment;
- explicit workload parameters and trial count;
- warm-up, reset, and trial-order procedure;
- raw experiment directories used in the analysis;
- analysis command and generated tables/figures;
- exclusions, failed runs, and deviations from the protocol.

For the paper, these items are recorded in `research/phase1-protocol.md`, the workflow definitions, `paper/data/` and `paper/summary.json`.

## 9. Running the AWS campaigns in your own account the AWS campaigns in your own account

The AWS workflows and `experiments/aws_*.py` read every account-specific identifier from configuration. Nothing account-specific is committed. Before running them, set these GitHub repository variables (Settings > Secrets and variables > Actions > Variables):

| Variable | Meaning |
|---|---|
| `AWS_ACCOUNT_ID` | Account the experiment must run in (checked before launch) |
| `AWS_ROLE_ARN`, `AWS_ROLE_NAME` | IAM role assumed through GitHub OIDC |
| `RESEARCH_VPC_ID`, `RESEARCH_SUBNET_ID`, `RESEARCH_SECURITY_GROUP_ID` | Network for the three hosts |
| `RESEARCH_AMI_ID` | Ubuntu AMI for all hosts |
| `RESEARCH_PROJECT_TAG` | Tag used to find and clean up research resources |
| `RESEARCH_INSTANCE_PROFILE` | EC2 instance profile with SSM access |

Then start `AWS Phase 1` from the Actions tab with a JSON list of groups, for example `["C1"]`. Campaigns and treatment orders are defined in `experiments/aws_phase1.py`. Each group publishes compact results to a `results` branch and uploads raw evidence as a workflow artifact.

Database passwords are generated per deployment and masked in logs. The PostgreSQL passwords in `k8s/` are development-only defaults for local ephemeral clusters.
