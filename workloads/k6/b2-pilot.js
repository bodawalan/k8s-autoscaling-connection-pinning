import http from "k6/http";
import { check } from "k6";

const BASE_URL = __ENV.BASE_URL || "http://127.0.0.1:8080";
const TARGET_PATH = __ENV.TARGET_PATH || "/work/db-hold?hold_ms=100&cpu_ms=2";

export const options = {
  discardResponseBodies: true,
  summaryTrendStats: ["avg", "min", "med", "max", "p(90)", "p(95)", "p(99)"],
  scenarios: {
    b2_connection_amplification: {
      executor: "ramping-arrival-rate",
      startRate: Number(__ENV.START_RPS || 20),
      timeUnit: "1s",
      preAllocatedVUs: Number(__ENV.PREALLOCATED_VUS || 300),
      maxVUs: Number(__ENV.MAX_VUS || 1500),
      stages: [
        { duration: __ENV.RAMP_UP || "1m", target: Number(__ENV.MID_RPS || 400) },
        { duration: __ENV.HIGH_RAMP || "1m", target: Number(__ENV.PEAK_RPS || 800) },
        { duration: __ENV.HOLD || "2m", target: Number(__ENV.PEAK_RPS || 800) },
        { duration: __ENV.RAMP_DOWN || "1m", target: Number(__ENV.END_RPS || 20) },
      ],
    },
  },
};

export default function () {
  const response = http.get(`${BASE_URL}${TARGET_PATH}`, {
    tags: { endpoint: "/work/db-hold" },
    timeout: __ENV.REQUEST_TIMEOUT || "5s",
  });

  check(response, {
    "status is 200": (r) => r.status === 200,
  });
}
