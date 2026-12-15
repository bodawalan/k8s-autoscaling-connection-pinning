import http from "k6/http";
import { check } from "k6";

export const BASE_URL = __ENV.BASE_URL || "http://localhost:8000";
export const TARGET_PATH = __ENV.TARGET_PATH || "/health/ready";

export function requestTarget() {
  const response = http.get(`${BASE_URL}${TARGET_PATH}`, {
    tags: { endpoint: TARGET_PATH },
    timeout: __ENV.REQUEST_TIMEOUT || "5s",
  });
  check(response, {
    "status is 200": (r) => r.status === 200,
  });
  return response;
}

export const thresholds = {
  http_req_failed: ["rate<0.01"],
};
