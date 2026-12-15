import { sleep } from "k6";
import { requestTarget, thresholds } from "./common.js";

export const options = {
  scenarios: {
    steady: {
      executor: "constant-vus",
      vus: Number(__ENV.VUS || 20),
      duration: __ENV.DURATION || "5m",
    },
  },
  thresholds,
};

export default function () {
  requestTarget();
  sleep(Number(__ENV.THINK_TIME_SECONDS || 0.1));
}
