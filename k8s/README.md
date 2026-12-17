# Kubernetes base manifests

`base.yaml` provides the reproducible base deployment used before applying experiment-specific autoscaling configurations. It does not define an HPA; `hpa-fixed-pool.yaml` adds the HPA used in the paper, and `b3b-replica-safe.yaml` sets the pool of 4 connections per pod.

For local smoke tests, build the application image as `k8s-db-aware-autoscaling:latest` and load it into the local cluster before applying the manifest.

```bash
kubectl apply --dry-run=client -f k8s/base.yaml
kubectl apply -f k8s/base.yaml
kubectl -n db-aware-autoscaling rollout status statefulset/postgres
kubectl -n db-aware-autoscaling rollout status deployment/app
```

The checked-in PostgreSQL credentials are development-only defaults for reproducible ephemeral experiments. Cloud runs must inject credentials through the experiment provisioning layer rather than reuse them.
