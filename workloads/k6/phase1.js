// Phase 1 workload: identical request mix and arrival profile to baseline-pilot.js,
// plus a 10-second window tag so latency, goodput and failures can be plotted over time.
import http from "k6/http";
import exec from "k6/execution";
import { check } from "k6";
import { Counter, Trend } from "k6/metrics";

const BASE_URL = __ENV.BASE_URL || "http://127.0.0.1:8080";
const ROW_COUNT = Number(__ENV.ROW_COUNT || 100000);
const CPU_MS = Number(__ENV.CPU_MS || 4);
const SLO_MS = Number(__ENV.SLO_MS || 400);
const WINDOW_MS = 10000;
const WINDOWS = 26; // 240 s scheduled plus drain

const dbAcquireMs = new Trend("db_acquire_ms", true);
const dbQueryMs = new Trend("db_query_ms", true);
const admissionWaitMs = new Trend("admission_wait_ms", true);
const goodRequests = new Counter("good_requests_total");
// Full client-observed latency: wall time around http.get(), including connection setup.
const fullMs = new Trend("full_request_ms", true);
const goodFull = new Counter("good_full_requests_total");

// Thresholds exist only to make k6 export per-window sub-metrics; each is true even for empty data.
const thresholds = {};
for (let w = 0; w < WINDOWS; w++) {
  thresholds[`http_req_duration{win:${w}}`] = ["p(99)>=0"];
  thresholds[`http_reqs{win:${w}}`] = ["count>=0"];
  thresholds[`good_requests_total{win:${w}}`] = ["count>=0"];
  thresholds[`good_full_requests_total{win:${w}}`] = ["count>=0"];
  thresholds[`http_req_failed{win:${w}}`] = ["rate>=0"];
}

export const options = {
  discardResponseBodies: true,
  noConnectionReuse: __ENV.NO_REUSE === "1",
  summaryTrendStats: ["avg", "min", "med", "max", "p(90)", "p(95)", "p(99)"],
  thresholds,
  scenarios: {
    autoscaling_baseline: {
      executor: "ramping-arrival-rate",
      startRate: Number(__ENV.START_RPS || 100),
      timeUnit: "1s",
      preAllocatedVUs: Number(__ENV.PREALLOCATED_VUS || 300),
      maxVUs: Number(__ENV.MAX_VUS || 1000),
      stages: [
        { target: Number(__ENV.MID_RPS || 250), duration: __ENV.RAMP1 || "45s" },
        { target: Number(__ENV.PEAK_RPS || 350), duration: __ENV.RAMP2 || "60s" },
        { target: Number(__ENV.PEAK_RPS || 350), duration: __ENV.HOLD || "90s" },
        { target: Number(__ENV.START_RPS || 100), duration: __ENV.RAMP_DOWN || "30s" },
      ],
    },
  },
};

export default function () {
  const sequence = (__ITER * 7919) + (__VU * 104729);
  const key = (sequence % ROW_COUNT) + 1;
  const write = ((sequence % 10) === 0);
  const win = String(
    Math.min(WINDOWS - 1, Math.max(0, Math.floor((Date.now() - exec.scenario.startTime) / WINDOW_MS))),
  );
  const started = Date.now();
  const response = http.get(
    `${BASE_URL}/work/calibration?key=${key}&write=${write}&cpu_ms=${CPU_MS}`,
    { timeout: __ENV.REQUEST_TIMEOUT || "5s", tags: { win } },
  );

  const acquireHeader = response.headers["X-Db-Acquire-Ms"];
  const queryHeader = response.headers["X-Db-Query-Ms"];
  const admissionHeader = response.headers["X-Admission-Wait-Ms"];
  if (acquireHeader !== undefined) {
    dbAcquireMs.add(Number(acquireHeader));
  }
  if (queryHeader !== undefined) {
    dbQueryMs.add(Number(queryHeader));
  }
  if (admissionHeader !== undefined) {
    admissionWaitMs.add(Number(admissionHeader));
  }

  const elapsed = Date.now() - started;
  fullMs.add(elapsed);
  const ok = response.status === 200;
  if (ok && elapsed <= SLO_MS) {
    goodFull.add(1, { win });
  }
  check(response, { "status is 200": () => ok });
  if (ok && response.timings.duration <= SLO_MS) {
    goodRequests.add(1, { win });
  }
}
