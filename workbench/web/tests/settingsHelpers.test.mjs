import assert from "node:assert/strict";
import test from "node:test";
import {
  areGlobalDefaultsEqual,
  extractGlobalDefaults,
  getBackendOptions,
  getEffortOptions,
  getModelOptionsForBackend,
  getParallelAgentOptions,
  reconcileGlobalDefaults,
} from "../src/components/settingsHelpers.ts";

const BASE = {
  default_backend: "agy",
  default_model: "gemini-4-neon-high",
  default_effort: "high",
  max_parallel_tasks: 6,
  auto_clarify: true,
  auto_decompose: true,
};

test("extractGlobalDefaults normalizes missing, boolean, and numeric fields cleanly", () => {
  assert.deepEqual(extractGlobalDefaults({}), {
    default_backend: "agy",
    default_model: "",
    default_effort: "high",
    max_parallel_tasks: 6,
    auto_clarify: true,
    auto_decompose: true,
  });

  assert.deepEqual(
    extractGlobalDefaults({
      default_backend: "claude",
      default_model: "opus",
      default_effort: "medium",
      max_parallel_tasks: 12,
      auto_clarify: false,
      auto_decompose: false,
    }),
    {
      default_backend: "claude",
      default_model: "opus",
      default_effort: "medium",
      max_parallel_tasks: 12,
      auto_clarify: false,
      auto_decompose: false,
    }
  );
});

test("reconcileGlobalDefaults preserves multi-field unsaved edits on unrelated refreshes", () => {
  const edited = {
    default_backend: "claude",
    default_model: "opus",
    default_effort: "low",
    max_parallel_tasks: 12,
    auto_clarify: false,
    auto_decompose: false,
  };

  // New object reference with identical server values (e.g. from task.updated bootstrap)
  const res = reconcileGlobalDefaults(edited, BASE, { ...BASE });
  assert.equal(res.draft, edited);
  assert.equal(res.baseline, BASE);
  assert.equal(areGlobalDefaultsEqual(res.draft, res.baseline), false);
});

test("reconcileGlobalDefaults adopts all updated server fields when form has no unsaved edits", () => {
  const incoming = {
    default_backend: "codex",
    default_model: "gpt-5.4",
    default_effort: "xhigh",
    max_parallel_tasks: 16,
    auto_clarify: false,
    auto_decompose: false,
  };

  const res = reconcileGlobalDefaults(BASE, BASE, incoming);
  assert.deepEqual(res.draft, incoming);
  assert.deepEqual(res.baseline, incoming);
  assert.equal(areGlobalDefaultsEqual(res.draft, res.baseline), true);
});

test("reconcileGlobalDefaults keeps backend+model paired and preserves mid-flight edits after save", () => {
  // User edited model locally while another tab changed backend+model and max_parallel_tasks
  const localModelEdit = { ...BASE, default_model: "gemini-4-carbon-high" };
  const externalUpdate = {
    ...BASE,
    default_backend: "claude",
    default_model: "opus",
    max_parallel_tasks: 8,
  };
  const merged = reconcileGlobalDefaults(localModelEdit, BASE, externalUpdate);
  assert.equal(merged.draft.default_backend, "agy");
  assert.equal(merged.draft.default_model, "gemini-4-carbon-high");
  assert.equal(merged.draft.max_parallel_tasks, 8);
  assert.deepEqual(merged.baseline, externalUpdate);

  // User submitted a multi-field save, then toggled auto_clarify while the POST was in flight
  const submitted = {
    default_backend: "claude",
    default_model: "sonnet",
    default_effort: "medium",
    max_parallel_tasks: 8,
    auto_clarify: true,
    auto_decompose: false,
  };
  const editedDuringSave = { ...submitted, auto_clarify: false };
  const afterSave = reconcileGlobalDefaults(editedDuringSave, submitted, { ...submitted });
  assert.equal(afterSave.draft.default_backend, "claude");
  assert.equal(afterSave.draft.default_model, "sonnet");
  assert.equal(afterSave.draft.default_effort, "medium");
  assert.equal(afterSave.draft.max_parallel_tasks, 8);
  assert.equal(afterSave.draft.auto_decompose, false);
  // Mid-flight edit is preserved and stays dirty relative to the saved baseline
  assert.equal(afterSave.draft.auto_clarify, false);
  assert.equal(afterSave.baseline.auto_clarify, true);
  assert.equal(areGlobalDefaultsEqual(afterSave.draft, afterSave.baseline), false);
});

test("select option helpers preserve saved non-preset values so selects never misrepresent state", () => {
  const backends = [
    {
      id: "agy",
      label: "Antigravity CLI (agy)",
      installed: true,
      authenticated: true,
      version: "1.0",
      auth_detail: "ok",
      binary: "/bin/agy",
      models: [{ id: "gemini-4-neon-high", label: "Gemini Neon (High)" }],
    },
  ];

  assert.equal(getBackendOptions(backends, "custom-cli")[0].id, "custom-cli");
  assert.equal(
    getModelOptionsForBackend(backends, "agy", "gemini-custom-preview")[0].id,
    "gemini-custom-preview"
  );
  assert.ok(getEffortOptions("max").some((o) => o.value === "max"));
  assert.deepEqual(getParallelAgentOptions(10), [2, 4, 6, 8, 10, 12, 16]);
});
