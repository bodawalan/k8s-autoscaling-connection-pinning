import { sleep } from "k6";
import { requestTarget, thresholds } from "./common.js";

export const options = {
  stages: [
    { duration: __ENV.RAMP_UP || "2m", target: Number(__ENV.PEAK_VUS || 80) },
    { duration: __ENV.HOLD || "5m", target: Number(__ENV.PEAK_VUS || 80) },
    { duration: __ENV.RAMP_DOWN || "2m", target: Number(__ENV.END_VUS || 10) },
  ],
  thresholds,
};

export default function () {
  requestTarget();
  sleep(Number(__ENV.THINK_TIME_SECONDS || 0.1));
}
