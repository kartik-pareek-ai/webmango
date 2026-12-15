import assert from "node:assert/strict";
import { test } from "node:test";

import worker from "../src/index.mjs";

const env = {
  GITHUB_TOKEN: "test-token",
  GITHUB_OWNER: "kartik-pareek-ai",
  GITHUB_REPO: "webmango",
  GITHUB_WORKFLOW: "daily-video.yml",
  GITHUB_REF: "main",
};

function mockFetch(t, implementation) {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = implementation;
  t.after(() => {
    globalThis.fetch = originalFetch;
  });
}

test("dispatches catchup when today's scheduled run is missing", async (t) => {
  const requests = [];
  mockFetch(t, async (url, init) => {
    requests.push({ url: String(url), init });
    if (init.method === "POST") {
      return new Response(null, { status: 204 });
    }
    return Response.json({ workflow_runs: [] });
  });

  await worker.scheduled(
    { scheduledTime: Date.UTC(2026, 11, 16, 1, 35) },
    env,
  );

  assert.equal(requests.length, 2);
  assert.match(requests[0].url, /actions\/workflows\/daily-video\.yml\/runs/);
  assert.match(
    requests[1].url,
    /actions\/workflows\/daily-video\.yml\/dispatches$/,
  );
  assert.deepEqual(JSON.parse(requests[1].init.body), {
    ref: "main",
    inputs: { mode: "catchup" },
  });
});

test("does not dispatch when today's run is active", async (t) => {
  const requests = [];
  mockFetch(t, async (url) => {
    requests.push(String(url));
    return Response.json({
      workflow_runs: [
        {
          id: 7,
          created_at: "2026-12-16T01:30:00Z",
          status: "in_progress",
          conclusion: null,
        },
      ],
    });
  });

  await worker.scheduled(
    { scheduledTime: Date.UTC(2026, 11, 16, 1, 35) },
    env,
  );

  assert.equal(requests.length, 1);
});

test("does not dispatch when today's run succeeded", async (t) => {
  let requestCount = 0;
  mockFetch(t, async () => {
    requestCount += 1;
    return Response.json({
      workflow_runs: [
        {
          id: 9,
          created_at: "2026-12-16T01:30:00Z",
          status: "completed",
          conclusion: "success",
        },
      ],
    });
  });

  await worker.scheduled(
    { scheduledTime: Date.UTC(2026, 11, 16, 1, 35) },
    env,
  );

  assert.equal(requestCount, 1);
});

test("retries after today's run failed", async (t) => {
  const requests = [];
  mockFetch(t, async (url, init) => {
    requests.push({ url: String(url), init });
    if (init.method === "POST") {
      return new Response(null, { status: 204 });
    }
    return Response.json({
      workflow_runs: [
        {
          id: 8,
          created_at: "2026-12-16T01:30:00Z",
          status: "completed",
          conclusion: "failure",
        },
      ],
    });
  });

  await worker.scheduled(
    { scheduledTime: Date.UTC(2026, 11, 16, 1, 35) },
    env,
  );

  assert.equal(requests.length, 2);
  assert.equal(requests[1].init.method, "POST");
});

test("stops after the daily run cap", async (t) => {
  let requestCount = 0;
  mockFetch(t, async () => {
    requestCount += 1;
    return Response.json({
      workflow_runs: [1, 2, 3].map((id) => ({
        id,
        created_at: "2026-12-16T01:30:00Z",
        status: "completed",
        conclusion: "failure",
      })),
    });
  });

  await worker.scheduled(
    { scheduledTime: Date.UTC(2026, 11, 16, 1, 35) },
    env,
  );

  assert.equal(requestCount, 1);
});

test("does not dispatch before the five-minute fallback window", async (t) => {
  let requestCount = 0;
  mockFetch(t, async () => {
    requestCount += 1;
    return Response.json({ workflow_runs: [] });
  });

  await worker.scheduled(
    { scheduledTime: Date.UTC(2026, 11, 16, 1, 30) },
    env,
  );

  assert.equal(requestCount, 0);
});
