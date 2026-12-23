import assert from "node:assert/strict";
import test from "node:test";
import {
  adjustSessionForUserEdit,
  applyLiveSegment,
  commitLiveSegment,
  createDictationSession,
  getDictationInputPresentation,
  revertDictationSession,
} from "../src/audio/voiceCapture.ts";

test("getDictationInputPresentation locks input while recording/transcribing and unlocks on idle", () => {
  const idlePlaceholder = "Ask a question or describe what to build in nix-config…";

  const idle = getDictationInputPresentation("idle", idlePlaceholder);
  assert.equal(idle.isActive, false);
  assert.equal(idle.isRecording, false);
  assert.equal(idle.isTranscribing, false);
  assert.equal(idle.isLocked, false);
  assert.equal(idle.placeholder, idlePlaceholder);
  assert.equal("badgeLabel" in idle, false);
  assert.equal("hintLabel" in idle, false);

  const recording = getDictationInputPresentation("recording", idlePlaceholder);
  assert.equal(recording.isActive, true);
  assert.equal(recording.isRecording, true);
  assert.equal(recording.isTranscribing, false);
  assert.equal(recording.isLocked, true);
  assert.match(recording.placeholder, /Listening/i);
  assert.doesNotMatch(recording.placeholder, /editable/i);

  const transcribing = getDictationInputPresentation("transcribing", idlePlaceholder);
  assert.equal(transcribing.isActive, true);
  assert.equal(transcribing.isRecording, false);
  assert.equal(transcribing.isTranscribing, true);
  assert.equal(transcribing.isLocked, true);
  assert.match(transcribing.placeholder, /Finalizing/i);

  const unlocked = getDictationInputPresentation("idle", idlePlaceholder);
  assert.equal(unlocked.isLocked, false);
  assert.equal(unlocked.placeholder, idlePlaceholder);
});

test("live dictation preserves concurrent user edits and cleanly reverts on cancel", () => {
  let value = "Fix header";
  let session = createDictationSession(value, value.length, value.length);

  // First live speech chunk streams in.
  ({ nextValue: value, nextSession: session } = applyLiveSegment(value, session, "and add voice status"));
  assert.equal(value, "Fix header and add voice status");

  // User edits text BEFORE the dictated segment while still recording.
  const editedBefore = "Urgent: " + value;
  session = adjustSessionForUserEdit(value, editedBefore, session);
  value = editedBefore;

  // Next interim refinement updates only the live dictated range, keeping user's prefix intact.
  ({ nextValue: value, nextSession: session } = applyLiveSegment(
    value,
    session,
    "and add live voice status"
  ));
  assert.equal(value, "Urgent: Fix header and add live voice status");

  // Natural pause commits the segment and a second phrase appends smoothly.
  session = commitLiveSegment(session);
  ({ nextValue: value, nextSession: session } = applyLiveSegment(value, session, "to both inputs."));
  assert.equal(value, "Urgent: Fix header and add live voice status to both inputs.");

  // Canceling reverts ONLY the dictated session text while preserving the user's manual edit before it.
  const reverted = revertDictationSession(value, session);
  assert.equal(reverted.nextValue, "Urgent: Fix header");
  assert.equal(reverted.selStart, "Urgent: Fix header".length);
  assert.equal(reverted.selEnd, "Urgent: Fix header".length);
});
