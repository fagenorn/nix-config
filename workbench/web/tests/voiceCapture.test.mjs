import assert from "node:assert/strict";
import test from "node:test";
import {
  adjustSessionForUserEdit,
  applyLiveSegment,
  commitLiveSegment,
  createBrowserSpeechTracker,
  createDictationSession,
  dedupeSegmentOverlap,
  getDictationInputPresentation,
  PcmSegmentBuffer,
  processBrowserSpeechResult,
  reconcileSegmentTranscript,
  revertDictationSession,
  TARGET_SAMPLE_RATE,
} from "../src/audio/voiceCapture.ts";

function makeConstantTone(durationSec, amplitude) {
  const len = Math.round(durationSec * TARGET_SAMPLE_RATE);
  const out = new Float32Array(len);
  for (let i = 0; i < len; i += 1) {
    out[i] = Math.sin((2 * Math.PI * 440 * i) / TARGET_SAMPLE_RATE) * amplitude;
  }
  return out;
}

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

test("reconcileSegmentTranscript prevents Stop finalization from erasing earlier previewed text", () => {
  const preview =
    "Could you review the transcription system because when I talk for a minute plus the beginning disappears";

  // 1. Normal growth & punctuation refinement passes through unchanged.
  const grown =
    "Could you review the transcription system, because when I talk for a minute plus the beginning disappears on stop.";
  assert.equal(reconcileSegmentTranscript(preview, grown, { isFinal: true }), grown);

  // 2. Leading-prefix truncation on Stop: final pass dropped the first 9 words and only returned the tail.
  const truncatedTail = "when I talk for a minute plus the beginning disappears right after stopping.";
  assert.equal(
    reconcileSegmentTranscript(preview, truncatedTail, { isFinal: true }),
    "Could you review the transcription system because when I talk for a minute plus the beginning disappears right after stopping."
  );

  // 3. Severe unexpected shrinkage on Stop preserves the previewed text instead of wiping it.
  assert.equal(reconcileSegmentTranscript(preview, "right after.", { isFinal: true }), preview);

  // 4. Empty response never erases preview.
  assert.equal(reconcileSegmentTranscript(preview, "   ", { isFinal: true }), preview);

  // 5. Tail-only continuation overlapping the last words appends cleanly without erasing the start.
  assert.equal(
    reconcileSegmentTranscript(preview, "the beginning disappears completely.", { isFinal: true }),
    "Could you review the transcription system because when I talk for a minute plus the beginning disappears completely."
  );
});

test("dedupeSegmentOverlap removes duplicated boundary words cleanly without stripping short articles", () => {
  assert.equal(
    dedupeSegmentOverlap(
      "Could you review the transcription system because",
      "transcription system because it drops earlier text."
    ),
    "it drops earlier text."
  );

  // Case and punctuation differences at the boundary still deduplicate.
  assert.equal(
    dedupeSegmentOverlap("We should optimize parameters,", "Parameters and add automated tests."),
    "and add automated tests."
  );

  // Fully overlapping repeat reduces to empty string.
  assert.equal(dedupeSegmentOverlap("hello world again", "world again"), "");

  // Short single-word function words ("the", "to", "a") are NOT erroneously stripped.
  assert.equal(dedupeSegmentOverlap("send it to", "to the server"), "to the server");
});

test("PcmSegmentBuffer adapts to ambient noise, finds low-energy split pauses, and keeps overlap clean", () => {
  // 1. Noisy room: steady 0.015 RMS fan hum should raise adaptive threshold so pauses are still detected.
  const noisyBuf = new PcmSegmentBuffer();
  let tMs = 1000;
  for (let i = 0; i < 40; i += 1) {
    // 0.1s frames of low-level ambient hum (amplitude 0.015 -> RMS ~0.0106)
    noisyBuf.push(makeConstantTone(0.1, 0.015), tMs);
    tMs += 100;
  }
  assert.equal(noisyBuf.hasSpeech(), false, "Ambient hum alone should not falsely stay locked in speech");
  assert.ok(noisyBuf.getEffectiveThreshold() > 0.012, "Adaptive threshold should rise above steady room noise");

  // Actual voice well above the noise floor triggers speech detection.
  noisyBuf.push(makeConstantTone(0.2, 0.12), tMs);
  tMs += 200;
  assert.equal(noisyBuf.hasSpeech(), true);

  // Returning to ambient hum lets silence duration grow cleanly for pause commit.
  for (let i = 0; i < 15; i += 1) {
    noisyBuf.push(makeConstantTone(0.1, 0.015), tMs);
    tMs += 100;
  }
  assert.ok(noisyBuf.getSilenceDurationMs(tMs) >= 1200, "Silence duration should advance during ambient hum");

  // 2. Pause-seeking split finder picks the quiet trough instead of chopping mid-word.
  const segBuf = new PcmSegmentBuffer({ speechRmsThreshold: 0.01, adaptiveVad: false });
  let segT = 0;
  // 13.0s speech, 0.3s quiet pause (13.0s..13.3s), 1.7s speech (13.3s..15.0s)
  segBuf.push(makeConstantTone(13.0, 0.12), (segT += 13000));
  segBuf.push(makeConstantTone(0.3, 0.0005), (segT += 300));
  segBuf.push(makeConstantTone(1.7, 0.12), (segT += 1700));

  const total = segBuf.getSegmentSampleCount();
  const minSplit = total - Math.round(2.5 * TARGET_SAMPLE_RATE); // 12.5s..15.0s
  const splitSample = segBuf.findLowEnergySplitSample(minSplit, total);
  const splitSec = splitSample / TARGET_SAMPLE_RATE;
  assert.ok(
    splitSec >= 12.95 && splitSec <= 13.35,
    `Expected split inside quiet trough [13.0s..13.3s], got ${splitSec.toFixed(3)}s`
  );

  // 3. Consuming with overlap retains the overlap + trailing speech after splitSample.
  const overlapSamples = Math.round(0.7 * TARGET_SAMPLE_RATE);
  segBuf.consumeSamples(splitSample, { overlapSamples }, segT);
  const expectedRemaining = total - (splitSample - overlapSamples);
  assert.equal(segBuf.getSegmentSampleCount(), expectedRemaining);
  assert.equal(segBuf.hasSpeech(), true);
  assert.equal(segBuf.hasNewSpeechSinceSnapshot(), true);
});

test("multi-minute dictation preserves every phrase across overlap splits and Stop", () => {
  // Simulate a 75-second continuous dictation (5 forced ~15s overlap segments + final stop).
  const chunks = [
    "First I want you to inspect the entire voice transcription pipeline from microphone capture",
    "from microphone capture all the way to the local speech server because after one minute",
    "because after one minute of continuous talking some earlier words seemed to vanish",
    "seemed to vanish right when I clicked the stop recording button in the composer",
    "in the composer so let us make long dictations completely reliable and verified with tests.",
  ];

  let value = "";
  let session = createDictationSession(value, 0, 0);
  let lastCommitted = "";

  for (let idx = 0; idx < chunks.length; idx += 1) {
    const raw = chunks[idx];
    const deduped = idx === 0 ? raw : dedupeSegmentOverlap(lastCommitted, raw);
    const reconciled = reconcileSegmentTranscript("", deduped, { isFinal: true });
    ({ nextValue: value, nextSession: session } = applyLiveSegment(value, session, reconciled));
    session = commitLiveSegment(session);
    lastCommitted = reconciled;
  }

  // Now simulate Stop receiving a truncated final response on a 6th short segment after previewing it.
  const finalPreview = "Also please check pause timing and tune the speech detection threshold carefully.";
  ({ nextValue: value, nextSession: session } = applyLiveSegment(value, session, finalPreview));
  const truncatedOnStop = "tune the speech detection threshold carefully.";
  const safeFinal = reconcileSegmentTranscript(finalPreview, truncatedOnStop, { isFinal: true });
  ({ nextValue: value, nextSession: session } = applyLiveSegment(value, session, safeFinal));
  session = commitLiveSegment(session);

  assert.equal(
    value,
    "First I want you to inspect the entire voice transcription pipeline from microphone capture " +
      "all the way to the local speech server because after one minute of continuous talking " +
      "some earlier words seemed to vanish right when I clicked the stop recording button " +
      "in the composer so let us make long dictations completely reliable and verified with tests. " +
      "Also please check pause timing and tune the speech detection threshold carefully."
  );
});

test("processBrowserSpeechResult never drops earlier preview text on partial Stop finalization", () => {
  let tracker = createBrowserSpeechTracker();
  let value = "";
  let session = createDictationSession(value, 0, 0);

  const applyBrowserEvent = (results, resultIndex, isStopping = false) => {
    const ev = {
      resultIndex,
      results: Object.assign([...results], { length: results.length }),
    };
    const out = processBrowserSpeechResult(tracker, ev, { isStopping });
    tracker = out.nextTracker;
    for (const seg of out.commitSegments) {
      ({ nextValue: value, nextSession: session } = applyLiveSegment(value, session, seg));
      session = commitLiveSegment(session);
    }
    if (out.liveInterim) {
      ({ nextValue: value, nextSession: session } = applyLiveSegment(value, session, out.liveInterim));
    }
  };

  // Two interim chunks visible during preview (neither finalized yet).
  applyBrowserEvent(
    [
      { isFinal: false, 0: { transcript: "At the start of this long dictation I explained the bug" } },
      { isFinal: false, 0: { transcript: "and now I am clicking stop" } },
    ],
    0
  );
  assert.equal(value, "At the start of this long dictation I explained the bug and now I am clicking stop");

  // Browser jumps resultIndex=1 and marks only index 1 final on Stop while index 0 is still unfinalized.
  applyBrowserEvent(
    [
      { isFinal: false, 0: { transcript: "At the start of this long dictation I explained the bug" } },
      { isFinal: true, 0: { transcript: "and now I am clicking stop" } },
    ],
    1,
    true
  );
  assert.equal(value, "At the start of this long dictation I explained the bug and now I am clicking stop");

  // Even if browser finalizes with a truncated tail-only transcript on Stop, earlier preview is preserved.
  applyBrowserEvent(
    [
      { isFinal: true, 0: { transcript: "and now I am clicking stop" } },
    ],
    0,
    true
  );
  assert.equal(value, "At the start of this long dictation I explained the bug and now I am clicking stop");
});
