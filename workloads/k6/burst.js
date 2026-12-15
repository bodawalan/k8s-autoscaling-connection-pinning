import { sleep } from "k6";
import { requestTarget, thresholds } from "./common.js";

export const options = {
  stages: [
    { duration: __ENV.WARMUP || "1m", target: Number(__ENV.BASE_VUS || 10) },
    { duration: __ENV.BURST_RAMP || "10s", target: Number(__ENV.BURST_VUS || 120) },
    { duration: __ENV.BURST_HOLD || "1m", target: Number(__ENV.BURST_VUS || 120) },
    { duration: __ENV.RECOVERY || "2m", target: Number(__ENV.BASE_VUS || 10) },
  ],
  thresholds,
};

export default function () {
  requestTarget();
  sleep(Number(__ENV.THINK_TIME_SECONDS || 0.05));
}
