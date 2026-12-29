import assert from "node:assert/strict";
import test from "node:test";
import {
  extractTaskUpdatedStatus,
  PURGE_ON_TASK_STATUSES,
  shouldRefreshOnStreamOpen,
} from "../src/hooks/streamHelpers.ts";

test("extractTaskUpdatedStatus reads backend nested task.status and falls back to top-level status", () => {
  assert.equal(
    extractTaskUpdatedStatus({ task: { id: "t1", status: "failed" } }),
    "failed"
  );
  assert.equal(
    extractTaskUpdatedStatus({ task: { id: "t1", status: "queued" }, status: "running" }),
    "queued"
  );
  assert.equal(extractTaskUpdatedStatus({ status: "shipped" }), "shipped");
  assert.equal(extractTaskUpdatedStatus({ task: {} }), "");
  assert.equal(extractTaskUpdatedStatus({}), "");
  assert.equal(extractTaskUpdatedStatus(null), "");
  assert.equal(extractTaskUpdatedStatus(undefined), "");
});

test("PURGE_ON_TASK_STATUSES purges terminal and retry-queued transitions but preserves active streaming", () => {
  for (const status of ["queued", "ready", "shipped", "failed", "stopped", "cancelled"]) {
    assert.equal(
      PURGE_ON_TASK_STATUSES.has(extractTaskUpdatedStatus({ task: { status } })),
      true,
      `Expected ${status} to purge task buffers`
    );
  }
  for (const status of ["running", "planning", "triaging", "verifying", "swarming", "shipping"]) {
    assert.equal(
      PURGE_ON_TASK_STATUSES.has(extractTaskUpdatedStatus({ task: { status } })),
      false,
      `Expected ${status} not to purge task buffers`
    );
  }
});

test("shouldRefreshOnStreamOpen recovers from failed initial bootstrap and refreshes on reconnect", () => {
  assert.equal(shouldRefreshOnStreamOpen(false, false), true);
  assert.equal(shouldRefreshOnStreamOpen(false, true), false);
  assert.equal(shouldRefreshOnStreamOpen(true, false), true);
  assert.equal(shouldRefreshOnStreamOpen(true, true), true);
});
