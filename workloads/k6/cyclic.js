import { sleep } from "k6";
import { requestTarget, thresholds } from "./common.js";

const low = Number(__ENV.LOW_VUS || 10);
const high = Number(__ENV.HIGH_VUS || 80);
const period = __ENV.PERIOD || "2m";

export const options = {
  stages: [
    { duration: period, target: high },
    { duration: period, target: low },
    { duration: period, target: high },
    { duration: period, target: low },
    { duration: period, target: high },
    { duration: period, target: low },
  ],
  thresholds,
};

export default function () {
  requestTarget();
  sleep(Number(__ENV.THINK_TIME_SECONDS || 0.1));
}
