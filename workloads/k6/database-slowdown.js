import { sleep } from "k6";
import { requestTarget, thresholds } from "./common.js";

// This workload does not manufacture database latency. Run it while the
// experiment orchestrator applies a documented PostgreSQL slowdown/fault.
// Keeping fault injection outside k6 separates offered load from DB treatment.
export const options = {
  scenarios: {
    database_slowdown: {
      executor: "constant-vus",
      vus: Number(__ENV.VUS || 40),
      duration: __ENV.DURATION || "8m",
    },
  },
  thresholds,
};

export default function () {
  requestTarget();
  sleep(Number(__ENV.THINK_TIME_SECONDS || 0.1));
}
