// One client sends 15 requests to a backend with the default RATE_LIMIT_CHAT (12/600).
// Requests 13 and later must get 429 with a Retry-After header.
// The limit is per client and per 10-minute window, so run it once per window. Give this backend its own
// IP_HASH_KEY: with the same key the chat.js run (same client IP, same database) uses up this client's window.
// A short FAKE_LLM_DELAY_MS keeps the 12 allowed calls quick.
import http from "k6/http";
import { check } from "k6";

const BASE_URL = __ENV.LIMITED_URL || "http://localhost:8001";

export const options = {
  vus: 1,
  iterations: 1,
  thresholds: { checks: ["rate==1"] },
};

export default function () {
  const params = { headers: { "content-type": "application/json" } };
  const body = JSON.stringify({ question: "On what date was Acme Ltd founded?" });
  const codes = [];
  let retryAfter = null;
  for (let i = 0; i < 15; i++) {
    const res = http.post(`${BASE_URL}/api/chat`, body, params);
    codes.push(res.status);
    if (res.status === 429) retryAfter = res.headers["Retry-After"];
  }
  console.log(`statuses: ${codes.join(" ")}  Retry-After: ${retryAfter}`);
  check(codes, {
    "first 12 answered": (c) => c.slice(0, 12).every((s) => s === 200),
    "13th to 15th rejected with 429": (c) => c.slice(12).every((s) => s === 429),
  });
  check(retryAfter, { "429 carries Retry-After (seconds)": (v) => Number(v) >= 1 });
}
