# k6 workloads

These scripts define repeatable offered-load shapes for the experiment suite. By default they call `/health/ready`, which executes a PostgreSQL `SELECT 1` through the service pool, so every request exercises the database path without creating synthetic benchmark data.

Run a workload with k6, for example:

```bash
k6 run -e BASE_URL=http://localhost:8000 workloads/k6/steady.js
k6 run -e BASE_URL=http://localhost:8000 -e PEAK_VUS=100 workloads/k6/ramp.js
```

**Workload used in the paper:** `phase1.js`, an open-loop ramping arrival rate (100 to 650 requests/s over 240 s) against `/work/calibration` with 4 ms of CPU work and about 10% writes. It tags each request with a 10 s window, counts good requests (HTTP 200 within the SLO), and also records full client-observed time including connection setup. `NO_REUSE=1` disables connection reuse. `baseline-pilot.js` is the earlier version without window tags.

Earlier workloads:

- `steady.js`: constant concurrency for a stable-load control period.
- `ramp.js`: gradual scale-up, hold, and scale-down.
- `burst.js`: fast load increase followed by recovery.
- `cyclic.js`: repeated low/high demand transitions to exercise autoscaling hysteresis.
- `database-slowdown.js`: constant offered load intended to run while orchestration applies a separately documented PostgreSQL slowdown. The script itself does not inject or pretend that a slowdown occurred.

Common environment variables are `BASE_URL`, `TARGET_PATH`, `REQUEST_TIMEOUT`, and `THINK_TIME_SECONDS`. Each script also exposes workload-specific duration and VU controls. Defaults are starting points for smoke testing; final experiment parameters must be recorded by the orchestration layer rather than inferred from these files.

The only shared threshold is an HTTP failure-rate guard (`rate<0.01`). No latency threshold is encoded because acceptable latency is an experimental outcome/criterion and must not be fabricated in the workload definition.
