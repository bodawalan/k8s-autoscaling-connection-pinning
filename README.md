# k8s-db-aware-autoscaling

Research implementation for coordinating Kubernetes autoscaling with an explicit database connection/concurrency budget in SLO-sensitive cloud-native microservices.

## Research question

Horizontal scaling can increase application capacity while also multiplying independent per-pod database connection pools. This project studies when that interaction becomes counterproductive and whether database-aware connection budgeting can reduce tail-latency SLO violations and database saturation.

## Planned system

- Python microservices with FastAPI
- PostgreSQL with asyncpg connection pools
- Kubernetes HPA baseline
- Prometheus metrics and OpenTelemetry instrumentation
- Database-aware controller implemented in Python
- PgBouncer comparison baseline
- k6 workload generation
- Python-based result processing and statistical analysis

## Evaluation plan

The primary configurations are:

1. Static replicas + fixed pool
2. Kubernetes HPA + fixed pool
3. Kubernetes HPA + tuned fixed pool
4. Kubernetes HPA + PgBouncer
5. Database-aware adaptive connection budgeting

Workloads will include steady, ramp, burst, cyclic, and database-slowdown scenarios.

## Research integrity

This repository is currently in the implementation/pre-results phase. No performance claim will be added without measured experimental data. Raw measurements, analysis code, software versions, and reproducibility instructions will be preserved with the final artifact.

## Status

Initial research scaffold. Implementation will be added incrementally with reproducible commits.
