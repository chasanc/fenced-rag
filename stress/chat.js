// /api/chat with 100 virtual users against a backend that uses the fake LLM with FAKE_LLM_DELAY_MS=DELAY_MS.
// The backend needs RATE_LIMIT_CHAT set high (the default 12/600 would answer 429 after 12 requests).
// Overhead = request time minus the fake model delay, i.e. everything the backend itself spends
// (rate limit, budget, embedding, hybrid search, citation check, log write). Pass: p95 < 50 ms.
import http from "k6/http";
import { check } from "k6";
import { Trend } from "k6/metrics";

const BASE_URL = __ENV.BASE_URL || "http://localhost:8000";
const DELAY_MS = Number(__ENV.DELAY_MS || 800); // must equal FAKE_LLM_DELAY_MS of the backend

const overhead = new Trend("chat_overhead_ms", true);

// Answerable questions from evals/canaries.yml (public tier), so retrieval passes the score cutoff.
const QUESTIONS = [
  "On what date was Acme Ltd founded?",
  "How many simultaneous mesh nodes does the Brindle Router X2 support?",
  "Within how many days of delivery can a customer return an unused product?",
  "What are the customer support hours?",
  "When does the Aldermoor distribution centre open?",
  "What code lets journalists request an Acme press kit?",
];

export const options = {
  scenarios: {
    chat: { executor: "constant-vus", vus: 100, duration: "60s" },
  },
  thresholds: {
    chat_overhead_ms: ["p(95)<50"],
    http_req_failed: ["rate==0"],
    checks: ["rate==1"],
  },
};

const params = { headers: { "content-type": "application/json" } };

export default function () {
  const question = QUESTIONS[Math.floor(Math.random() * QUESTIONS.length)];
  const res = http.post(`${BASE_URL}/api/chat`, JSON.stringify({ question }), params);
  overhead.add(res.timings.duration - DELAY_MS);
  check(res, {
    "status 200": (r) => r.status === 200,
    "answered, not refused": (r) => r.status === 200 && r.json("refused") === false,
  });
}
