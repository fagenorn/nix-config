import assert from "node:assert/strict";
import test from "node:test";
import { api } from "../src/api.ts";

test("api encodes all dynamic path parameters with encodeURIComponent", async () => {
  const seen = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    seen.push({ url: String(url), method: init?.method || "GET" });
    return new Response(JSON.stringify({ ok: true }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };
  try {
    const tricky = "a/b?c#d..e";
    const enc = encodeURIComponent(tricky);
    await api.getTask(tricky);
    await api.getDiff(tricky);
    await api.answerQuestions(tricky, { q1: "yes" });
    await api.approvePlan(tricky);
    await api.sendMessage(tricky, "hi");
    await api.stopTask(tricky);
    await api.retryTask(tricky);
    await api.shipTask(tricky);
    await api.createPr(tricky);
    await api.summarizeTask(tricky);
    await api.archiveTask(tricky, true);
    await api.deleteTask(tricky);
    await api.updateProject(tricky, { name: "x" });
    await api.deleteProject(tricky);
    await api.releaseProject(tricky);
    await api.getAsk(tricky);
    await api.stopAsk(tricky);
    await api.turnAskIntoSprint(tricky);
    await api.deleteAsk(tricky);

    for (const entry of seen) {
      assert.ok(entry.url.includes(enc), `Expected encoded segment in ${entry.url}`);
      assert.ok(!entry.url.includes("?"), `Unencoded '?' must not appear in ${entry.url}`);
      assert.ok(!entry.url.includes("#"), `Unencoded '#' must not appear in ${entry.url}`);
      assert.ok(!entry.url.includes("/a/b"), `Unencoded '/' must not split path in ${entry.url}`);
    }
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("api.transcribeAudio aborts with a clear timeout error when request hangs", async () => {
  const origFetch = globalThis.fetch;
  globalThis.fetch = (_url, init) =>
    new Promise((_resolve, reject) => {
      init?.signal?.addEventListener("abort", () => {
        reject(new DOMException("Aborted", "AbortError"));
      });
    });
  try {
    const blob = new Blob([new Uint8Array([1, 2, 3])], { type: "audio/wav" });
    await assert.rejects(
      () => api.transcribeAudio(blob, { timeoutMs: 25 }),
      /timed out/i
    );
  } finally {
    globalThis.fetch = origFetch;
  }
});
