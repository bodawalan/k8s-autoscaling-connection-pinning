# Adaptive controller contract

This document is the implementation contract for the database-budget controller before pilot tuning. Numeric values are starting points, not validated constants; the pilot-derived values are frozen in a tagged commit before the official matrix.

## Capacity model

The pilot uses two distinct capacity quantities and does not substitute one for the other.

- **B_cap = 80 physical application sessions.** PostgreSQL is configured with
  `max_connections=100`; 20 sessions are reserved for administration and
  non-experiment use. B_cap therefore protects against physical connection
  exhaustion.
- **G_sat = 2 concurrently executing database operations.** The direct,
  counterbalanced PostgreSQL calibration found that concurrency 2 is the
  smallest tested value reaching at least 95% of the maximum median throughput
  with zero failures. G_sat is an empirical useful-concurrency reference, not a
  PostgreSQL connection limit.

The B3/B3b pilot isolates physical pool sizing before adaptive control:

- **B3:** offline-tuned fixed pool, `p_i = 10` for every pod.
- **B3b:** replica-safe fixed pool,
  `p_i = floor(B_cap / N_max) = floor(80 / 20) = 4`.

At `N_max=20`, B3 can expose 200 configured pool slots while B3b is bounded
at 80. G_sat is recorded as a database-pressure reference in this phase; it is
not silently reinterpreted as a physical pool cap.

## B5 integration stages

The first B5 pilot keeps the already validated B3b physical pool ceiling
(`p_i = 4`) and adds one centralized logical admission gate. This isolates the
adaptive-concurrency treatment from physical pool-rebuild effects. The gate is
initialized above the calibrated useful-concurrency reference and is allowed to
decrease under sustained database pressure and increase under sustained
admission pressure after the configured hold-off/cooldown.

The pilot gate configuration is:

- calibrated useful concurrency reference `G_sat = 2`;
- logical gate bounds 1..8, initial value 8;
- decrease factor 0.75;
- additive increase step 2 in LOW and 1 in MEDIUM;
- 30 s decrease hold-off and 45 s increase cooldown;
- 5 s controller cycle, with two consecutive intervals required for HIGH and
  WANTS_MORE.

The controller records every observation and decision. A later B5 integration
stage may redistribute physical pool maxima dynamically, but no paper claim may
attribute an effect to physical pool rebuilding unless that mechanism is
actually enabled and measured.

## B5-v2 pre-official redesign after repeated negative pilot

Four counterbalanced matched B3b-vs-B5-v1 pairs at 250 RPS reproduced the
same service-level failure mode: the logical gate collapsed toward G_sat,
admission wait approached the 400 ms SLO, and B5-v1 had much lower goodput and
much higher failure rate than B3b in every pair.

This is preserved as a valid negative pilot result. It motivated one
mechanism-level redesign before the official matrix:

- `G_sat=2` remains a calibrated useful-concurrency reference and telemetry
  value, but active concurrency above G_sat no longer counts by itself as a
  DB_HIGH signal.
- DB_HIGH now requires corroboration from at least two of: query-p95 ratio,
  physical session pressure, and PostgreSQL active-session wait-state
  fraction.
- DB_LOW requires all three of those database-side signals to be low.
- Gate bounds, initial gate, decrease factor, hold-off/cooldown, persistence,
  admission timeout, B3b physical pool size, and matched 250-RPS workload are
  unchanged for the B5-v2 pilot.

The purpose of B5-v2 is to test whether the earlier collapse was caused by
treating the DB-only G_sat calibration as a hard application-level pressure
trigger. No superiority claim is made from the redesign pilot.

## Signals

Database pressure uses only database-side evidence:

- PostgreSQL CPU utilization;
- application-owned PostgreSQL session ratio relative to B_cap;
- observed active database concurrency relative to the calibrated G_sat reference (telemetry only in B5-v2);
- query p95 relative to the calibrated low-load value;
- PostgreSQL active-session wait-state fraction.

Starting HIGH / LOW thresholds are:

- DB CPU: 0.80 / 0.65;
- session ratio: 0.85 / 0.65;
- query-p95 ratio: 2.0 / 1.25;
- DB-wait ratio: 2.0 / 1.25.

DB_HIGH requires at least two database-side HIGH signals for K_db consecutive intervals. DB_LOW requires all four database-side signals below their LOW thresholds for K_db intervals. Every other state is MEDIUM.

Admission wait is not a database-pressure signal. WANTS_MORE requires admission-wait p95 >= 20 ms plus an SLO miss for K_queue intervals. An SLO miss is successful-request p99 above the configured SLO, admission 503 share above 0.5% of offered requests, or a timeout.

## Budget update

Let B_floor = ready_replicas * min_pool_size.

The pilot policy is:

1. If DB_HIGH and at least 30 s has passed since the last decrease, set B_next = floor(beta * B).
2. Otherwise, if WANTS_MORE is true, DB_HIGH is false, and at least 45 s has passed since the last budget change:
   - add alpha in DB_LOW;
   - add max(1, floor(alpha/2)) in DB_MEDIUM.
3. Otherwise hold.
4. Clamp B_next to [B_floor, B_cap].

A floor-driven increase caused by HPA scale-out is logged separately from a queue-driven increase.

The 30 s decrease hold-off exists because session drain, pool transition, Prometheus scraping, and signal persistence delay the observable effect of a cut. K_db and K_queue counters reset after every actual budget change.

Delta is minimum spacing between completed controller cycles. A new cycle starts only after the previous reconfiguration/acknowledgement sequence finishes.

## Physical pools and logical admission gates

Each pod has two limits:

- p_i: physical asyncpg pool maximum, which bounds PostgreSQL sessions;
- g_i: logical limit on concurrent database leases, which can change without rebuilding the pool.

Shrink order: lower g_i, drain in-flight work, then shrink the physical pool when the target change is material.

Growth order: enlarge the physical pool first, acknowledge it, then raise g_i.

A physical rebuild is material when a pod target changes by at least two connections, a replica-set change requires redistribution, or current physical maxima would violate the next budget.

## Shrink-before-grow safety

After required shrinks acknowledge:

- C_ack = sum of acknowledged physical pool maxima;
- C_after = C_ack + planned physical growth.

Do not issue growth unless C_after <= B_next. Re-check the acknowledged total after growth.

## Safe mode

A missed required acknowledgement or controller lease expiry enters safe mode. Pods lower the gate and converge toward p_safe = floor(B_cap / N_max).

Safe mode ends only after controller heartbeat recovery, acknowledgement from all currently ready pods, total acknowledged physical maxima within B_cap, and two intervals without DB_HIGH. Normal mode resumes from the acknowledged total.

If a pod remains unable to acknowledge a required transition for 90 s, the experiment controller recycles that pod so its PostgreSQL sessions are released. The exact Kubernetes mechanism is an implementation detail and must be recorded in the run manifest.

## Metrics and claims

Latency percentiles use successful 2xx responses only. A timeout, HTTP 5xx, or successful request slower than the SLO counts as a request-level SLO violation.

Goodput is the rate of 2xx responses that complete within the SLO. A latency claim must be accompanied by goodput and error-rate guardrails so rejection cannot create an artificial improvement.

Superiority claims are limited to the workload regions named by the hypotheses. Elsewhere the experiment uses predefined non-inferiority margins.

## Pilot gate

Before the official matrix, the pilot must show:

- B2 reproduces connection amplification under at least one calibrated operating condition;
- B5 recovers after a budget decrease while admission wait remains elevated;
- repeated cuts are suppressed during the decrease hold-off;
- LOW and MEDIUM states produce different increase steps;
- pool-rebuild stall and end-to-end control lag are measured;
- B3 and B3b are implemented before any B5 superiority claim is evaluated.

Only after these checks are stable are controller values frozen and tagged. The B3/B3b baseline pilot must precede B5 comparative claims; the direct calibration artifacts remain separate evidence for G_sat.
