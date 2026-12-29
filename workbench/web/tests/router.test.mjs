import assert from "node:assert/strict";
import test from "node:test";
import { HOME_ROUTE, parseRoute, routeToUrl, safeDecodeSegment } from "../src/router.ts";

test("safeDecodeSegment decodes normal IDs and rejects path traversal or malformed encodings", () => {
  assert.equal(safeDecodeSegment("task_abc123"), "task_abc123");
  assert.equal(safeDecodeSegment("proj_123-xyz"), "proj_123-xyz");
  assert.equal(safeDecodeSegment("  task_1  "), "task_1");

  // Reject path traversal & slashes (raw or percent-encoded)
  assert.equal(safeDecodeSegment(".."), null);
  assert.equal(safeDecodeSegment("%2e%2e"), null);
  assert.equal(safeDecodeSegment("a..b"), null);
  assert.equal(safeDecodeSegment("a%2Fb"), null);
  assert.equal(safeDecodeSegment("a%5Cb"), null);
  assert.equal(safeDecodeSegment("..%2F..%2Fetc%2Fpasswd"), null);
  assert.equal(safeDecodeSegment("foo\\bar"), null);

  // Reject empty or invalid percent-encoding
  assert.equal(safeDecodeSegment(""), null);
  assert.equal(safeDecodeSegment("   "), null);
  assert.equal(safeDecodeSegment("%E0%A4%A"), null);
});

test("parseRoute rejects traversal segments and falls back cleanly to HOME_ROUTE", () => {
  assert.deepEqual(parseRoute("/tasks/..%2Fsecret"), HOME_ROUTE);
  assert.deepEqual(parseRoute("/projects/%2e%2e"), HOME_ROUTE);
  assert.deepEqual(parseRoute("/tasks/foo%5Cbar"), HOME_ROUTE);
  assert.deepEqual(parseRoute("/projects/a%2Fb"), HOME_ROUTE);

  // Valid task route with malicious ?project= query drops invalid project param safely
  assert.deepEqual(parseRoute("/tasks/task_42", "?project=..%2Fevil"), {
    nav: "all",
    selectedProjectId: null,
    selectedTaskId: "task_42",
  });

  // Valid task route with valid ?project= query preserves both
  assert.deepEqual(parseRoute("/tasks/task_42", "?project=proj_9"), {
    nav: "project",
    selectedProjectId: "proj_9",
    selectedTaskId: "task_42",
  });
});

test("routeToUrl encodes dynamic segments round-trip cleanly", () => {
  const url = routeToUrl({
    nav: "project",
    selectedProjectId: "proj_1",
    selectedTaskId: "task_2",
  });
  assert.equal(url, "/tasks/task_2?project=proj_1");
  assert.deepEqual(parseRoute("/tasks/task_2", "?project=proj_1"), {
    nav: "project",
    selectedProjectId: "proj_1",
    selectedTaskId: "task_2",
  });
});
