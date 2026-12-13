// /api/health at a constant 500 requests per second for 30 s. Fails the run if p95 >= 10 ms or any request fails.
import http from "k6/http";

const BASE_URL = __ENV.BASE_URL || "http://localhost:8000";

export const options = {
  scenarios: {
    health: {
      executor: "constant-arrival-rate",
      rate: 500,
      timeUnit: "1s",
      duration: "30s",
      preAllocatedVUs: 100,
      maxVUs: 400,
    },
  },
  thresholds: {
    http_req_duration: ["p(95)<10"],
    http_req_failed: ["rate==0"],
  },
};

export default function () {
  http.get(`${BASE_URL}/api/health`);
}
