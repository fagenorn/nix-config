import assert from "node:assert/strict";
import test from "node:test";
import {
  evaluateSettingsUpdate,
  extractTaskUpdatedStatus,
  PURGE_ON_TASK_STATUSES,
  reconcileBootstrapSettings,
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

test("evaluateSettingsUpdate rejects stale out-of-order versions and resets cleanly across server restarts", () => {
  const initial = { version: 5, epoch: "se_a" };

  // Older SSE event arriving after a newer HTTP save is ignored
  const stale = evaluateSettingsUpdate(initial, { version: 4, epoch: "se_a" });
  assert.equal(stale.apply, false);
  assert.deepEqual(stale.nextCursor, initial);

  // Same or newer version in same epoch is accepted
  const newer = evaluateSettingsUpdate(initial, { version: 6, epoch: "se_a" });
  assert.equal(newer.apply, true);
  assert.deepEqual(newer.nextCursor, { version: 6, epoch: "se_a" });

  // Server restart (new epoch) resets cursor even if numeric version starts low again
  const restarted = evaluateSettingsUpdate(newer.nextCursor, { version: 1, epoch: "se_b" });
  assert.equal(restarted.apply, true);
  assert.deepEqual(restarted.nextCursor, { version: 1, epoch: "se_b" });
});

test("reconcileBootstrapSettings prevents an older in-flight bootstrap from clobbering freshly saved settings", () => {
  const oldSettings = { default_backend: "agy", default_effort: "high", auto_clarify: true };
  const newSettings = { default_backend: "claude", default_effort: "low", auto_clarify: false };
  const evenNewer = { default_backend: "codex", default_effort: "medium", auto_clarify: false };

  // 1. Slow bootstrap started at mutationSeq=0 finishes after user saved v1 at mutationSeq=1
  const clobberGuard = reconcileBootstrapSettings(newSettings, oldSettings, {
    cursor: { version: 1, epoch: "se_a" },
    bootMeta: { version: 0, epoch: "se_a" },
    startedMutationSeq: 0,
    currentMutationSeq: 1,
  });
  assert.equal(clobberGuard.preservedPrevious, true);
  assert.deepEqual(clobberGuard.settings, newSettings);
  assert.deepEqual(clobberGuard.nextCursor, { version: 1, epoch: "se_a" });

  // 2. Even without version metadata, an in-flight bootstrap started before a local save cannot clobber it
  const noVerGuard = reconcileBootstrapSettings(newSettings, oldSettings, {
    cursor: { version: -1, epoch: "" },
    bootMeta: null,
    startedMutationSeq: 0,
    currentMutationSeq: 1,
  });
  assert.equal(noVerGuard.preservedPrevious, true);
  assert.deepEqual(noVerGuard.settings, newSettings);

  // 3. A bootstrap that actually observed a strictly newer server version (v2 > v1) is accepted
  const freshBoot = reconcileBootstrapSettings(newSettings, evenNewer, {
    cursor: { version: 1, epoch: "se_a" },
    bootMeta: { version: 2, epoch: "se_a" },
    startedMutationSeq: 0,
    currentMutationSeq: 1,
  });
  assert.equal(freshBoot.preservedPrevious, false);
  assert.deepEqual(freshBoot.settings, evenNewer);
  assert.deepEqual(freshBoot.nextCursor, { version: 2, epoch: "se_a" });

  // 4. Server restart (epoch changed) adopts fresh bootstrap settings cleanly
  const restartBoot = reconcileBootstrapSettings(evenNewer, oldSettings, {
    cursor: { version: 2, epoch: "se_a" },
    bootMeta: { version: 0, epoch: "se_b" },
    startedMutationSeq: 1,
    currentMutationSeq: 1,
  });
  assert.equal(restartBoot.preservedPrevious, false);
  assert.deepEqual(restartBoot.settings, oldSettings);
  assert.deepEqual(restartBoot.nextCursor, { version: 0, epoch: "se_b" });
});
