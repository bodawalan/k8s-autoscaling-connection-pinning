# Experiment orchestration

`run_experiment.py` runs exactly one existing k6 workload and writes raw evidence under `results/raw/`. It does not calculate paper results or infer conclusions.

Requirements: Python 3.12+, k6, and (for Kubernetes snapshots) kubectl configured for the target cluster.

```bash
python experiments/run_experiment.py steady \
  --label hpa-fixed-pool \
  --base-url http://localhost:8000 \
  --metrics-url http://localhost:8000/metrics \
  --env VUS=20 --env DURATION=5m
```

Each run gets a UTC timestamped directory containing `metadata.json`, the k6 summary export, k6 stdout/stderr, and `samples.jsonl`. Metadata records the workload, explicit environment overrides, tool versions, Git revision, timestamps, elapsed time, and k6 exit code. During the run, the collector samples Kubernetes deployments/pods/HPAs and optionally the service Prometheus endpoint. Collection errors are recorded in the sample rather than silently discarded.

Use `--label` for the experimental configuration (for example `hpa-fixed-pool` or `pgbouncer`). Keep workload parameters explicit with repeated `--env KEY=VALUE` flags so runs can be reproduced from metadata.

The `database-slowdown` workload still requires a separately controlled and documented database treatment. This orchestrator intentionally does not inject an unspecified slowdown. Fault injection should be added only after its mechanism, duration, and recovery procedure are defined.

Raw result directories should be preserved unchanged. The later analysis stage will read these artifacts and produce derived tables/figures separately.
