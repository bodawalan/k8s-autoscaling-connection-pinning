# Phase 1 protocol (pre-registered 2026-12-13, before any Phase 1 run)

Status: frozen when merged to `main`. Changes after the first Phase 1 run go in the Amendments section only, with the reason and the date.

## Why Phase 1
The stress campaign (run 48213280917) and the v3 screening campaigns left two questions open:

1. **What limits SLO goodput under the ramp-and-burst workload: autoscaler lag, or shared capacity?** HPA took about 180 s to reach 16-17 replicas while offered load reached 650 requests/s at about 90 s. Pool size and PgBouncer changed database-side metrics by 2.5-3.7x but goodput by under 7%.
2. **Is there a connection-ceiling cliff?** With `max_connections = 100`, replicas x pool above the ceiling should fail abruptly. No campaign has reached that regime (the largest observed peak was 81 sessions).

Phase 1 answers these with the existing architecture. It does not evaluate any admission or budget policy.

## Campaign A: lag versus capacity (4 groups)
Fixed pool of 4 per pod, no admission controller, no proxy. Treatments:

| ID | Replicas | Autoscaling |
|---|---|---|
| hpa-pool4 | 2, then HPA 2-20 (CPU 70%) | yes (reference; replicates earlier B3b) |
| static8-pool4 | 8 | no |
| static16-pool4 | 16 | no |
| static20-pool4 | 20 | no |

Pre-scaled runs start at the stated replica count and are never autoscaled.

## Campaign B: connection ceiling (4 groups)
20 static replicas, no autoscaling. Treatments:

| ID | Pool per pod | Nominal slots | Path |
|---|---|---|---|
| static20-pool4 | 4 | 80 | direct |
| static20-pool6 | 6 | 120 | direct |
| static20-pool10 | 10 | 200 | direct |
| static20-pool10-proxy | 10 | 200 | PgBouncer, transaction mode, default pool 20, `max_client_conn` raised to 600 so the client limit does not confound |

`max_connections` is 100 (3 slots are reserved for superusers, so 97 are usable by the application).

## Design
- One group = one fresh three-host AWS deployment (same hosts, software pins and workload as the final stress campaign) running all four treatments of its campaign in a Williams-design order (each treatment occupies each position once and follows every other treatment once across the four groups). Orders are fixed in `experiments/aws_phase1.py`.
- Workload unchanged: 100 -> 350 -> 650 requests/s, 45 s + 45 s ramps, 120 s hold, 30 s ramp-down; 4 ms CPU; about 10% writes; 400 ms SLO; 5 s client timeout.
- The database table is reset before each treatment.
- Each group is the unit of replication. n = 4 groups per treatment per campaign.

## Measurements
Primary: SLO goodput (count of HTTP 200 within 400 ms divided by 240 s), HTTP failure fraction, dropped-arrival fraction, success and all-request p99.

Added in Phase 1 (not available before): 10-second-window series of requests, good requests, failures and p99 (k6 tags); database host CPU sampled every 2 s; PostgreSQL log counts of connection-slot errors per run; application log error counts.

Secondary: sampled sessions, active sessions, replica count, application CPU, query p95.

## Pre-specified readings
These are descriptive thresholds, not significance tests. With four groups the smallest possible exact two-sided sign-flip p-value is 0.125, so no statistical-significance claim will be made.

**Campaign A**
- *Lag-dominated*: mean goodput of static16-pool4 exceeds hpa-pool4 by at least 20%, in at least 3 of 4 groups.
- *Capacity-dominated*: the difference is within +/-10% in at least 3 of 4 groups, and static8/16/20 differ from one another by under 10%.
- *Replica-limited*: goodput rises by at least 15% from static8 to static16 in at least 3 of 4 groups.
- Anything else is reported as inconclusive.

**Campaign B**
- *Cliff present*: static20-pool10 has failure fraction of at least 1% and at least 5x that of static20-pool4, in at least 3 of 4 groups, with connection-slot errors in the PostgreSQL log.
- *Proxy removes the cliff*: static20-pool10-proxy has failure fraction of at most 1% in all 4 groups.
- If no treatment shows connection-slot errors, the result is "no cliff reached under this workload" and is reported as such.

## Validity rules
- A run is offered-load valid if dropped arrivals are at most 1% (reported, not used to exclude failures that the system itself causes).
- A group is infrastructure-invalid only for provisioning, SSM or evidence-collection failures unrelated to a treatment. An infrastructure-invalid group is rerun once with the same group ID. Treatment-caused failures stay in the data.
- No run-level cherry-picking, no re-ordering, no tuning of any setting after the first run.

## Budget and stopping
- Planned: 8 groups (about 4 hours of machine time).
- Estimated cost is 0.35 USD per group (on-demand c6i.2xlarge + m6i.large + c6i.large for about 0.6 h). Billing is not audited by this repository.
- Stop launching at an estimated 30 USD cumulative; hard cap 50 USD.
- Pause and diagnose after two consecutive infrastructure failures.

## Reporting commitments
All 32 planned runs and any failed groups are reported. Results are published as compact CSV files on the `results` branch (run-level, window-level and monitor-level) with SHA-256 hashes of the raw evidence. Raw archives remain Actions artifacts.

## Amendments
### 2026-12-14 (before any other group was run)
First dispatch of A1 (run 49222124016) completed all four treatments and cleanup, but the summarize/publish step crashed (the summarizer did not skip evidence files without k6 metrics), so no compact files were published. The four run-level goodput values were recorded in the job log: hpa-pool4 209.2, static8-pool4 507.4, static16-pool4 507.8, static20-pool4 507.8 good req/s. Fix: summarizer now skips such files. A1 is repeated once, with the identical order, as a replicate. Both A1 executions are reported; the summary notes which is which. No other design element changed. Cost impact: one extra group (about 0.35 USD).

### 2026-12-14 amendment 2: Campaign C, pre-registered after Campaign A and before any Campaign C run
**Reason.** In all four Campaign A groups, every static configuration (8, 16 or 20 pods) met the 400 ms SLO for essentially all offered requests (about 507.8 good req/s, which is the whole offered load). HPA met about 42%. The 10-second series show that HPA stays at roughly 35% good requests through the 650 req/s hold even after it reaches 16-17 ready pods, while 8 static pods serve the same load. Lag alone does not explain this. The hypothesis is that **client connection pinning** is responsible: k6 reuses keep-alive TCP connections, and kube-proxy balances per connection, so connections opened while only 2 pods existed stay on those pods after scale-out.

**Campaign C (4 groups, same Williams orders, same workload).** Pool 4, direct to PostgreSQL.

| ID | Replicas | Client connection reuse |
|---|---|---|
| hpa-pool4 | HPA 2-20 | on (replicates A) |
| hpa-pool4-noreuse | HPA 2-20 | off (k6 `noConnectionReuse`) |
| static8-pool4-noreuse | 8 static | off (cost-of-no-reuse control) |
| hpa-min8-pool4 | HPA 8-20 | on (practical mitigation: higher floor) |

Added measurement: per-pod CPU at each 2 s sample (`pods.csv`) and, per run, the median over busy samples of (max pod CPU / median pod CPU).

**Pre-specified readings.**
- *Pinning supported*: hpa-pool4-noreuse goodput is at least 1.5x hpa-pool4 in at least 3 of 4 groups, **and** hpa-pool4 shows a busy-sample max/median pod CPU ratio of at least 2 while hpa-pool4-noreuse shows at most 1.5, in at least 3 of 4 groups.
- *Pinning not supported*: the goodput ratio is under 1.2 in at least 3 of 4 groups.
- *No-reuse is cheap*: static8-pool4-noreuse is within 10% of 507.8 good req/s in all groups. If not, the hpa-noreuse comparison is confounded by connection-setup cost, and this is reported.
- *Higher floor mitigates*: hpa-min8-pool4 reaches at least 95% of the static8-pool4 Campaign A mean.
- Anything else: inconclusive.

Budget: 4 groups, about 1.40 USD estimated, for a cumulative Phase 1 estimate of about 4.90 USD.

### 2026-12-14 amendment 3: Campaign B rerun and C2 rerun (written after B and C first executions)
**Campaign B, first execution (run 49335546310).** All four groups stopped early at the first treatment in which PostgreSQL logged connection-slot errors. Cause: a harness bug. The log-count command applied its output redirect only to the `|| true` branch, so when grep found matches no count file was written and evidence retrieval failed. The bug triggers only when the database ceiling is hit, so Campaigns A and C are unaffected. Runs completed before the stop (k6 summaries and monitors retrieved): B1 static20-pool4 and static20-pool6; B2 static20-pool6; B3 static20-pool10; B4 static20-pool10-proxy and static20-pool10. These six runs are reported as "first execution, partial". The fix wraps the command in braces. Campaign B is rerun in full (B1-B4, same orders); the pre-specified readings are evaluated on the complete rerun, with the partial runs reported alongside.

**Campaign C (run 49362852886).** C1, C3 and C4 completed. C2 failed during K3s installation (infrastructure; no treatment ran) and is rerun once with the same group ID, as the validity rules allow. The compact summaries for C were empty because the summarizer accepted only A/B group names; it now accepts any letter. A dispatch-only workflow (`phase1-resummarize.yml`, no AWS access) re-summarizes the stored raw artifacts and publishes them under `phase1-resummary/` on the `results` branch. Run-level goodput for C1, C3 and C4 was also printed in the job logs.

Budget: 5 additional groups, about 1.75 USD, for a cumulative Phase 1 estimate of about 7 USD.

### 2026-12-14 amendment 4: goodput definition check and Campaign D (full client-observed latency), before any Campaign D run
**Goodput definition.** The summarizer used the k6 counter rate, whereas this protocol defines goodput as the qualifying count divided by 240 s. Recomputing all 48 primary runs as (sum of per-window good counts) / 240 s reproduces every published value to within 0.1 req/s (maximum relative difference < 0.1%). From now on the summarizer reports count / 240 (`goodput_rps`) and keeps the k6 rate as `goodput_k6_rate`. Earlier compact files are preserved unchanged.

**Reason for Campaign D.** An external pre-submission review noted that k6 `http_req_duration` excludes connection setup (`http_req_blocked`, `http_req_connecting`). The no-reuse treatments open a new connection for every request, so their SLO check may omit time the client observed.

**Design.** Same four treatments, orders, workload and hosts as Campaign C. The k6 script additionally records the wall-clock time around each `http.get()` call (`full_request_ms`) and counts good requests under that definition (`good_full_requests_total`, also per 10 s window). The original definition is still recorded.

**Pre-specified readings.**
- *Finding robust to full latency*: hpa-pool4-noreuse full-latency goodput is at least 1.5x hpa-pool4 full-latency goodput in at least 3 of 4 groups, and static8-pool4-noreuse full-latency goodput is within 10% of 507.8 req/s in all groups.
- *Finding not robust*: the full-latency ratio is below 1.2 in at least 3 of 4 groups.
- *Replication*: the Campaign C readings (goodput ratio, CPU concentration, floor mitigation) are re-evaluated on D under the original definition.
- Anything else: inconclusive.

Budget: 4 groups, about 1.40 USD; cumulative Phase 1 estimate about 8.40 USD.
