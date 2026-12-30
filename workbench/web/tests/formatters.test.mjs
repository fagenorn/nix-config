import assert from "node:assert/strict";
import test from "node:test";
import {
  formatDuration,
  formatTaskDuration,
  formatTokens,
  formatToolDuration,
  formatUsd,
  isFiniteNumber,
  summarizeToolParameters,
} from "../src/components/formatters.ts";

test("formatToolDuration skips null, undefined, and non-finite durations from in-progress live tools", () => {
  assert.equal(formatToolDuration(null), null);
  assert.equal(formatToolDuration(undefined), null);
  assert.equal(formatToolDuration(Number.NaN), null);
  assert.equal(formatToolDuration(Number.POSITIVE_INFINITY), null);
  assert.equal(formatToolDuration(-0.5), null);
  // Defensive runtime check if an untyped JSON payload carries a non-number
  assert.equal(formatToolDuration("1.2"), null);

  assert.equal(formatToolDuration(0), "0.0s");
  assert.equal(formatToolDuration(0.24), "0.2s");
  assert.equal(formatToolDuration(12.36), "12.4s");
});

test("formatUsd handles missing, null, zero, and positive cost values safely", () => {
  assert.equal(formatUsd(null), null);
  assert.equal(formatUsd(undefined), null);
  assert.equal(formatUsd(Number.NaN), null);
  assert.equal(formatUsd(Number.POSITIVE_INFINITY), null);
  assert.equal(formatUsd(-1), null);

  assert.equal(formatUsd(0), "$0.00");
  assert.equal(formatUsd(0, { hideZero: true }), null);
  assert.equal(formatUsd(null, { hideZero: true }), null);
  assert.equal(formatUsd(0.05, { hideZero: true }), "$0.05");
  assert.equal(formatUsd(1.236), "$1.24");
});

test("formatDuration and formatTaskDuration handle missing and valid elapsed times", () => {
  assert.equal(formatDuration(null), "0s");
  assert.equal(formatDuration(undefined), "0s");
  assert.equal(formatDuration(Number.NaN), "0s");
  assert.equal(formatDuration(-10), "0s");
  assert.equal(formatDuration(0), "0s");
  assert.equal(formatDuration(45.2), "45s");
  assert.equal(formatDuration(125), "2m 5s");
  assert.equal(formatDuration(120), "2m");
  assert.equal(formatDuration(3660), "1h 1m");
  assert.equal(formatDuration(7200), "2h");

  assert.equal(formatTaskDuration(null), null);
  assert.equal(formatTaskDuration(undefined), null);
  assert.equal(formatTaskDuration(0), null);
  assert.equal(formatTaskDuration(-5), null);
  assert.equal(formatTaskDuration(95), "1m 35s");
});

test("formatTokens handles null, zero, and scaled token counts", () => {
  assert.equal(formatTokens(null), "0");
  assert.equal(formatTokens(undefined), "0");
  assert.equal(formatTokens(Number.NaN), "0");
  assert.equal(formatTokens(-100), "0");
  assert.equal(formatTokens(0), "0");
  assert.equal(formatTokens(842), "842");
  assert.equal(formatTokens(1_500), "1.5k");
  assert.equal(formatTokens(2_450_000), "2.5M");
});

test("summarizeToolParameters handles null, missing, and non-string parameter shapes", () => {
  assert.equal(summarizeToolParameters(null), "{}");
  assert.equal(summarizeToolParameters(undefined), "{}");
  assert.equal(summarizeToolParameters({ CommandLine: "npm test" }), "npm test");
  assert.equal(summarizeToolParameters({ command: "git status" }), "git status");
  assert.equal(summarizeToolParameters({ Path: "/repo/a.ts" }), "/repo/a.ts");
  assert.equal(summarizeToolParameters({ file_path: "src/app.ts" }), "src/app.ts");
  assert.equal(
    summarizeToolParameters({ CommandLine: 123, query: "toFixed" }),
    '{"CommandLine":123,"query":"toFixed"}'
  );
  assert.equal(isFiniteNumber(42), true);
  assert.equal(isFiniteNumber(null), false);
});
