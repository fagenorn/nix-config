import assert from "node:assert/strict";
import test from "node:test";
import {
  formatWaitingOn,
  getProgressSteps,
  getUnmetPrerequisites,
  humanizePhase,
  parseDependsOn,
} from "../src/components/humanize.ts";

test("parseDependsOn parses valid JSON arrays, dedupes, and ignores malformed values", () => {
  assert.deepEqual(parseDependsOn(undefined), []);
  assert.deepEqual(parseDependsOn(""), []);
  assert.deepEqual(parseDependsOn("not-json"), []);
  assert.deepEqual(parseDependsOn('{"a": 1}'), []);
  assert.deepEqual(parseDependsOn('["t1", "t2", "t1", "", 42, "  t3  "]'), ["t1", "t2", "t3"]);
});

test("getUnmetPrerequisites and formatWaitingOn only treat shipped prerequisites as met", () => {
  const tasks = [
    { id: "t1", title: "Schema migration", status: "shipped" },
    { id: "t2", title: "API endpoints", status: "running" },
    { id: "t3", title: "UI types", status: "ready" },
    { id: "t4", title: "Auth middleware", status: "queued" },
    { id: "t5", title: "Worker tests", status: "failed" },
  ];
  const byId = new Map(tasks.map((t) => [t.id, t]));

  // Shipped dependency is satisfied
  assert.deepEqual(getUnmetPrerequisites({ depends_on_json: '["t1"]' }, byId), []);
  assert.equal(formatWaitingOn([]), "");

  // Ready (unshipped) dependency is still unmet (matches backend _dependency_state)
  const unmetReady = getUnmetPrerequisites({ depends_on_json: '["t1", "t3"]' }, byId);
  assert.deepEqual(unmetReady, [{ id: "t3", title: "UI types", status: "ready" }]);
  assert.equal(formatWaitingOn(unmetReady), "Waiting on UI types");

  const unmetTwo = getUnmetPrerequisites({ depends_on_json: '["t1", "t2", "t3"]' }, byId);
  assert.deepEqual(unmetTwo, [
    { id: "t2", title: "API endpoints", status: "running" },
    { id: "t3", title: "UI types", status: "ready" },
  ]);
  assert.equal(formatWaitingOn(unmetTwo), "Waiting on API endpoints, UI types");

  const unmetThree = getUnmetPrerequisites({ depends_on_json: '["t2", "t4", "t5"]' }, byId);
  assert.equal(formatWaitingOn(unmetThree), "Waiting on API endpoints, Auth middleware +1 more");

  // Unknown prerequisite ID falls back gracefully to the ID
  const unmetMissing = getUnmetPrerequisites({ depends_on_json: '["t_missing"]' }, byId);
  assert.equal(formatWaitingOn(unmetMissing), "Waiting on t_missing");
});

test("cancelled status is supported in humanizePhase and getProgressSteps", () => {
  assert.equal(humanizePhase("cancelled"), "Cancelled");
  const steps = getProgressSteps("cancelled");
  assert.equal(steps.length, 4);
  assert.ok(steps.every((s) => s.state === "pending"));
});
