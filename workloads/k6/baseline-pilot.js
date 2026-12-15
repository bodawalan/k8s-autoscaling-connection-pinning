import http from "k6/http";
import { check } from "k6";
import { Counter, Trend } from "k6/metrics";

const BASE_URL = __ENV.BASE_URL || "http://127.0.0.1:8080";
const ROW_COUNT = Number(__ENV.ROW_COUNT || 100000);
const CPU_MS = Number(__ENV.CPU_MS || 4);
const SLO_MS = Number(__ENV.SLO_MS || 400);

const dbAcquireMs = new Trend("db_acquire_ms", true);
const dbQueryMs = new Trend("db_query_ms", true);
const admissionWaitMs = new Trend("admission_wait_ms", true);
const goodRequests = new Counter("good_requests_total");

export const options = {
  discardResponseBodies: true,
  summaryTrendStats: ["avg", "min", "med", "max", "p(90)", "p(95)", "p(99)"],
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
  const response = http.get(
    `${BASE_URL}/work/calibration?key=${key}&write=${write}&cpu_ms=${CPU_MS}`,
    { timeout: __ENV.REQUEST_TIMEOUT || "5s" },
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

  const ok = response.status === 200;
  check(response, { "status is 200": () => ok });
  if (ok && response.timings.duration <= SLO_MS) {
    goodRequests.add(1);
  }
}
