import assert from "node:assert/strict";
import test from "node:test";
import {
  buildSprintDraftFromAskThread,
  consumeComposerDraft,
  looksLikeQuestion,
  resolveComposerRouting,
  resolveComposerShortcutAction,
} from "../src/components/composerHandoff.ts";

test("converting a question-heavy Quick Ask thread locks composer routing to sprint submission", () => {
  const thread = {
    id: "ask_123",
    project_id: "proj_nix",
    title: "How does retry backoff work?",
    messages: [
      {
        id: "m1",
        role: "user",
        content: "How does retry backoff work right now?",
        created_at: "2026-12-22T20:00:00Z",
      },
      {
        id: "m2",
        role: "assistant",
        content: "Retries use a fixed 2s sleep. Would you like to inspect exponential backoff?",
        created_at: "2026-12-22T20:00:05Z",
      },
      {
        id: "m3",
        role: "user",
        content: "What if we cap retries at 3 with jitter?",
        created_at: "2026-12-22T20:00:30Z",
      },
      {
        id: "m4",
        role: "assistant",
        content: "Capping retries at 3 with jitter would prevent thundering herds. Should we proceed?",
        created_at: "2026-12-22T20:00:36Z",
      },
    ],
  };

  const draft = buildSprintDraftFromAskThread(thread, 1001);
  assert.equal(draft.forceSprint, true);
  assert.equal(draft.source, "quick_ask");
  assert.equal(draft.sourceThreadId, "ask_123");
  assert.equal(draft.projectId, "proj_nix");
  assert.equal(draft.nonce, 1001);
  assert.match(draft.text, /How does retry backoff work right now\?/);
  assert.match(draft.text, /What if we cap retries at 3 with jitter\?/);
  assert.match(draft.text, /Context from Quick Ask:/);

  // Even though the text begins with a question and ends with '?', it must NEVER route back to Quick Ask.
  assert.equal(looksLikeQuestion(draft.text), false);

  const routing = resolveComposerRouting({
    prompt: draft.text,
    attachmentCount: 0,
    sprintLocked: true,
  });
  assert.equal(routing.sprintLocked, true);
  assert.equal(routing.questionDetected, false);
  assert.equal(routing.primaryAction, "sprint");
  assert.equal(resolveComposerShortcutAction(routing, false), "sprint");
  assert.equal(resolveComposerShortcutAction(routing, true), "ask");

  // Editing the converted draft into another question still stays in sprint mode until cleared/submitted.
  const editedRouting = resolveComposerRouting({
    prompt: "Can we also cover timeout edge cases?",
    attachmentCount: 0,
    sprintLocked: true,
  });
  assert.equal(editedRouting.questionDetected, false);
  assert.equal(editedRouting.primaryAction, "sprint");
  assert.equal(resolveComposerShortcutAction(editedRouting, false), "sprint");
});

test("normal composer smart-routing still detects standalone read-only questions when not sprint-locked", () => {
  const questionRouting = resolveComposerRouting({
    prompt: "How many hosts are configured?",
    attachmentCount: 0,
    sprintLocked: false,
  });
  assert.equal(questionRouting.sprintLocked, false);
  assert.equal(questionRouting.questionDetected, true);
  assert.equal(questionRouting.primaryAction, "ask");
  assert.equal(resolveComposerShortcutAction(questionRouting, false), "ask");
  assert.equal(resolveComposerShortcutAction(questionRouting, true), "sprint");

  const actionRouting = resolveComposerRouting({
    prompt: "Fix the retry backoff logic?",
    attachmentCount: 0,
    sprintLocked: false,
  });
  assert.equal(actionRouting.questionDetected, false);
  assert.equal(actionRouting.primaryAction, "sprint");
  assert.equal(resolveComposerShortcutAction(actionRouting, false), "sprint");
  assert.equal(resolveComposerShortcutAction(actionRouting, true), "ask");
});

test("consumeComposerDraft applies each draft once and never re-injects stale drafts", () => {
  const draft = buildSprintDraftFromAskThread(
    {
      id: "ask_42",
      project_id: "proj_a",
      title: "Why is sync slow?",
      messages: [
        { id: "u1", role: "user", content: "Why is sync slow?", created_at: "2026-12-22T20:00:00Z" },
      ],
    },
    500
  );

  // First consumption on Activity view (no selectedProjectId) applies prompt, project, and sprint lock.
  const first = consumeComposerDraft(draft, null, null);
  assert.equal(first.applied, true);
  assert.equal(first.nextConsumedNonce, 500);
  assert.equal(first.nextProjectId, "proj_a");
  assert.equal(first.nextPrompt, draft.text);
  assert.deepEqual(first.nextHandoff, {
    source: "quick_ask",
    threadId: "ask_42",
    title: "Why is sync slow?",
  });

  // Re-running effect (e.g. after switching selectedProjectId) with same nonce does NOT re-inject.
  const replay = consumeComposerDraft(draft, first.nextConsumedNonce, "proj_b");
  assert.equal(replay.applied, false);
  assert.equal(replay.nextConsumedNonce, 500);

  // After parent clears draft to null, nothing re-injects.
  const cleared = consumeComposerDraft(null, first.nextConsumedNonce, "proj_b");
  assert.equal(cleared.applied, false);

  // A subsequent Turn into sprint click with a newer nonce applies cleanly.
  const secondDraft = buildSprintDraftFromAskThread(
    {
      id: "ask_43",
      project_id: "proj_b",
      title: "What changed in CI?",
      messages: [],
    },
    501
  );
  const second = consumeComposerDraft(secondDraft, first.nextConsumedNonce, "proj_b");
  assert.equal(second.applied, true);
  assert.equal(second.nextConsumedNonce, 501);
  assert.equal(second.nextProjectId, undefined);
  assert.equal(second.nextPrompt, "What changed in CI?");
  assert.equal(second.nextHandoff?.threadId, "ask_43");
});

test("buildSprintDraftFromAskThread clips very long assistant answers cleanly", () => {
  const longAnswer = "A".repeat(2000);
  const draft = buildSprintDraftFromAskThread(
    {
      id: "ask_long",
      project_id: "proj_a",
      title: "Explain architecture",
      messages: [
        { id: "u1", role: "user", content: "Explain architecture", created_at: "2026-12-22T20:00:00Z" },
        { id: "a1", role: "assistant", content: longAnswer, created_at: "2026-12-22T20:00:02Z" },
      ],
    },
    777
  );

  assert.ok(draft.text.includes("Context from Quick Ask:\n" + "A".repeat(1600) + "…"));
  assert.equal(draft.text.includes("A".repeat(1601)), false);
});

test("looksLikeQuestion recognizes Quick Ask context marker anywhere in the text", () => {
  // Leading whitespace, dictation, or inline prefix before the marker must still suppress question routing.
  assert.equal(
    looksLikeQuestion("   Context from Quick Ask:\nThere are 12 open issues?"),
    false
  );
  assert.equal(
    looksLikeQuestion("Can we turn this into a sprint? Context from Quick Ask: 12 open issues found?"),
    false
  );
  assert.equal(
    looksLikeQuestion("Dictated preface — context from quick ask: details follow?"),
    false
  );
});
