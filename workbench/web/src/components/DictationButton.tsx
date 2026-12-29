import { forwardRef, useCallback, useEffect, useImperativeHandle, useRef, useState } from "react";
import { Loader2, Mic, Square, X } from "lucide-react";
import { api } from "../api";
import {
  type BrowserSpeechRecognition,
  type BrowserSpeechTracker,
  convertBlobToMono16kWav,
  createBrowserSpeechTracker,
  dedupeSegmentOverlap,
  type DictationPhase,
  getBrowserSpeechRecognitionCtor,
  LivePcmCapture,
  mimeToFilename,
  pickSupportedAudioMime,
  processBrowserSpeechResult,
  reconcileSegmentTranscript,
  TARGET_SAMPLE_RATE,
} from "../audio/voiceCapture";
import type { TranscribeStatus } from "../types";

export type { DictationPhase };

export interface DictationHandle {
  toggle: () => void;
  cancel: () => void;
  isRecording: () => boolean;
}

interface Props {
  onBeforeStart?: () => void;
  /** Called as live words arrive for the active utterance segment. */
  onLiveTranscript?: (text: string) => void;
  /** Called when the active utterance segment is committed (natural pause, long-segment split, or Stop). */
  onCommitSegment?: () => void;
  /** Called when a recording session finishes normally after Stop. */
  onSessionEnd?: () => void;
  /** Called when the user cancels (X or Esc) so the caller can revert only this session's text. */
  onCancel?: () => void;
  /** Called whenever dictation transitions between idle, recording, and transcribing. */
  onPhaseChange?: (phase: DictationPhase) => void;
  /** Simple one-shot fallback callback when caller does not supply live streaming callbacks. */
  onTranscript?: (text: string) => void;
  onError?: (message: string) => void;
  disabled?: boolean;
  compact?: boolean;
}

const LIVE_CADENCE_MS = 650;
const MIN_SNAPSHOT_SAMPLES = Math.round(TARGET_SAMPLE_RATE * 0.25); // 250 ms
const SILENCE_COMMIT_MS = 1200; // 1.2 s natural pause commits the active segment cleanly
const SOFT_SEGMENT_DURATION_MS = 10_000; // after 10 s, split at the first brief breath pause
const SOFT_PAUSE_COMMIT_MS = 260; // micro-pause threshold once past soft segment duration
const MAX_SEGMENT_DURATION_MS = 15_000; // hard cap for non-stop speech (split at low-energy trough + overlap)
const SPLIT_SEARCH_WINDOW_MS = 2500; // look back up to 2.5 s to split between words, not mid-word
const SEGMENT_OVERLAP_MS = 700; // keep 700 ms overlap across forced mid-speech splits so no word is cut
const SEGMENT_OVERLAP_SAMPLES = Math.round((SEGMENT_OVERLAP_MS / 1000) * TARGET_SAMPLE_RATE);
const FAILSAFE_BUFFER_DURATION_MS = 24_000; // if commits keep failing, advance safely so buffer never snowballs
const FATAL_SPEECH_ERRORS = new Set(["not-allowed", "service-not-allowed", "audio-capture", "network"]);

// Shared short-TTL status probe so multiple composers don't repeat /api/transcribe/status on mount.
let cachedStatus: { value: TranscribeStatus; at: number } | null = null;
let inflightStatus: Promise<TranscribeStatus> | null = null;
const STATUS_TTL_MS = 20_000;

async function fetchStatusCached(force = false): Promise<TranscribeStatus> {
  const now = Date.now();
  if (!force && cachedStatus && now - cachedStatus.at < STATUS_TTL_MS) {
    return cachedStatus.value;
  }
  if (!inflightStatus) {
    inflightStatus = api
      .transcribeStatus()
      .then((value) => {
        cachedStatus = { value, at: Date.now() };
        return value;
      })
      .catch(() => {
        const fallback: TranscribeStatus = {
          available: false,
          state: "unavailable",
          provider: "omlx",
          model: "parakeet-v3",
        };
        cachedStatus = { value: fallback, at: Date.now() };
        return fallback;
      })
      .finally(() => {
        inflightStatus = null;
      });
  }
  return inflightStatus;
}

function formatElapsed(seconds: number): string {
  const mins = Math.floor(seconds / 60);
  const secs = seconds % 60;
  return `${mins}:${secs < 10 ? "0" : ""}${secs}`;
}

function isAbortError(err: unknown): boolean {
  return (
    (err instanceof DOMException && err.name === "AbortError") ||
    (err instanceof Error && err.name === "AbortError")
  );
}

export const DictationButton = forwardRef<DictationHandle, Props>(function DictationButton(
  {
    onBeforeStart,
    onLiveTranscript,
    onCommitSegment,
    onSessionEnd,
    onCancel,
    onPhaseChange,
    onTranscript,
    onError,
    disabled = false,
    compact = false,
  },
  ref
) {
  const [phase, setPhase] = useState<DictationPhase>("idle");
  const [elapsedSec, setElapsedSec] = useState(0);
  const [sttStatus, setSttStatus] = useState<TranscribeStatus | null>(cachedStatus?.value ?? null);

  const phaseRef = useRef<DictationPhase>("idle");
  phaseRef.current = phase;
  const notifiedPhaseRef = useRef<DictationPhase>("idle");

  // Keep latest callbacks in refs so timers/async continuations never hold stale closures.
  const cbRef = useRef({
    onBeforeStart,
    onLiveTranscript,
    onCommitSegment,
    onSessionEnd,
    onCancel,
    onPhaseChange,
    onTranscript,
    onError,
  });
  cbRef.current = {
    onBeforeStart,
    onLiveTranscript,
    onCommitSegment,
    onSessionEnd,
    onCancel,
    onPhaseChange,
    onTranscript,
    onError,
  };

  const streamRef = useRef<MediaStream | null>(null);
  const captureRef = useRef<LivePcmCapture | null>(null);
  const recorderRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<BlobPart[]>([]);
  const mimeRef = useRef<string>("");

  const rafRef = useRef<number | null>(null);
  const timerRef = useRef<number | null>(null);
  const pollTimerRef = useRef<number | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const sessionIdRef = useRef(0);
  const mountedRef = useRef(true);
  const isStartingRef = useRef(false);
  const inFlightRef = useRef(false);
  const cancelledRef = useRef(false);
  const stoppingRef = useRef(false);
  const segmentTextRef = useRef("");
  const lastGoodSnapshotSamplesRef = useRef(0);
  const lastCommittedTailRef = useRef("");
  const pendingOverlapDedupeRef = useRef(false);
  const committedPartsRef = useRef<string[]>([]);

  const speechRecRef = useRef<BrowserSpeechRecognition | null>(null);
  const speechTrackerRef = useRef<BrowserSpeechTracker>(createBrowserSpeechTracker());
  const speechRestartsRef = useRef(0);
  const speechFatalErrorRef = useRef(false);

  // Direct DOM refs for the 3 hairline level bars — zero React re-renders per animation frame.
  const bar0Ref = useRef<HTMLSpanElement>(null);
  const bar1Ref = useRef<HTMLSpanElement>(null);
  const bar2Ref = useRef<HTMLSpanElement>(null);

  useEffect(() => {
    let active = true;
    fetchStatusCached().then((st) => {
      if (active) setSttStatus(st);
    });
    return () => {
      active = false;
    };
  }, []);

  const stopPollingTimer = useCallback(() => {
    if (pollTimerRef.current !== null) {
      window.clearInterval(pollTimerRef.current);
      pollTimerRef.current = null;
    }
  }, []);

  const stopMeterAndTimer = useCallback(() => {
    if (rafRef.current !== null) {
      cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
    }
    if (timerRef.current !== null) {
      window.clearInterval(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const releaseTracks = useCallback(() => {
    const stream = streamRef.current;
    streamRef.current = null;
    if (stream) {
      for (const track of stream.getTracks()) {
        try {
          track.onended = null;
          track.stop();
        } catch {
          // ignore
        }
      }
    }
  }, []);

  const startLevelMeterFromAnalyser = useCallback((analyser: AnalyserNode | null) => {
    if (!analyser) return;
    try {
      const data = new Uint8Array(analyser.fftSize);
      const weights = [0.68, 1.0, 0.78];

      const tick = () => {
        if (phaseRef.current !== "recording") return;
        analyser.getByteTimeDomainData(data);
        let sumSq = 0;
        for (let i = 0; i < data.length; i += 1) {
          const v = (data[i] - 128) / 128;
          sumSq += v * v;
        }
        const rms = Math.sqrt(sumSq / data.length);
        // Map typical voice RMS (~0.01-0.25) smoothly into [0.22, 1.0]
        const level = Math.min(1, Math.max(0.22, 0.22 + rms * 4.2));
        const bars = [bar0Ref.current, bar1Ref.current, bar2Ref.current];
        for (let i = 0; i < bars.length; i += 1) {
          const el = bars[i];
          if (el) {
            const scaled = Math.min(1, Math.max(0.2, level * weights[i]));
            el.style.transform = `scaleY(${scaled.toFixed(3)})`;
          }
        }
        rafRef.current = requestAnimationFrame(tick);
      };
      rafRef.current = requestAnimationFrame(tick);
    } catch {
      // Non-fatal: recording works even without Web Audio visualization
    }
  }, []);

  const startElapsedTimer = useCallback(() => {
    setElapsedSec(0);
    const started = Date.now();
    timerRef.current = window.setInterval(() => {
      setElapsedSec(Math.floor((Date.now() - started) / 1000));
    }, 500);
  }, []);

  const applySafeSegmentText = useCallback((rawText: string, isFinal = false): string => {
    const trimmed = (rawText || "").trim();
    if (!trimmed) return segmentTextRef.current;

    const deduped = pendingOverlapDedupeRef.current
      ? dedupeSegmentOverlap(lastCommittedTailRef.current, trimmed)
      : trimmed;
    if (!deduped) {
      return segmentTextRef.current;
    }

    const reconciled = reconcileSegmentTranscript(segmentTextRef.current, deduped, { isFinal });
    if (reconciled && reconciled !== segmentTextRef.current) {
      segmentTextRef.current = reconciled;
      cbRef.current.onLiveTranscript?.(reconciled);
    }
    return segmentTextRef.current;
  }, []);

  const commitActiveSegment = useCallback(
    (consumedSamples: number, opts: { overlapSamples?: number } = {}) => {
      const text = segmentTextRef.current.trim();
      const overlapSamples = Math.max(0, opts.overlapSamples ?? 0);
      if (text) {
        committedPartsRef.current.push(text);
        lastCommittedTailRef.current = text;
        pendingOverlapDedupeRef.current = overlapSamples > 0;
        cbRef.current.onCommitSegment?.();
      } else {
        pendingOverlapDedupeRef.current = false;
      }
      segmentTextRef.current = "";
      lastGoodSnapshotSamplesRef.current = 0;
      const capture = captureRef.current;
      if (capture) {
        if (consumedSamples > 0) {
          capture.consumeSamples(consumedSamples, { overlapSamples });
        } else {
          capture.resetSegment();
        }
      }
    },
    []
  );

  const runLiveSnapshot = useCallback(
    async (opts: { commitAfter: boolean; splitSampleCount?: number; overlapSamples?: number }) => {
      const capture = captureRef.current;
      if (!capture || inFlightRef.current || cancelledRef.current || stoppingRef.current) return;

      const snap = capture.snapshotWav(opts.splitSampleCount);
      if (!snap) return;

      const mySession = sessionIdRef.current;
      const ctrl = new AbortController();
      abortRef.current = ctrl;
      inFlightRef.current = true;

      try {
        const res = await api.transcribeAudio(snap.blob, {
          filename: "dictation.wav",
          signal: ctrl.signal,
        });
        if (cancelledRef.current || mySession !== sessionIdRef.current) return;

        const clean = (res.text || "").trim();
        if (clean) {
          applySafeSegmentText(clean, opts.commitAfter);
          lastGoodSnapshotSamplesRef.current = Math.max(lastGoodSnapshotSamplesRef.current, snap.sampleCount);
        }

        if (opts.commitAfter && !stoppingRef.current) {
          if (clean) {
            commitActiveSegment(snap.sampleCount, { overlapSamples: opts.overlapSamples ?? 0 });
          } else if (segmentTextRef.current.trim() && lastGoodSnapshotSamplesRef.current > 0) {
            // Empty decode on a forced commit: preserve earlier preview and only consume up to what decoded cleanly.
            commitActiveSegment(lastGoodSnapshotSamplesRef.current, {
              overlapSamples: Math.min(SEGMENT_OVERLAP_SAMPLES, lastGoodSnapshotSamplesRef.current),
            });
          }
        }
      } catch (err: unknown) {
        if (isAbortError(err) || cancelledRef.current || mySession !== sessionIdRef.current) {
          return;
        }
        cachedStatus = null;
        cbRef.current.onError?.(err instanceof Error ? err.message : "Voice transcription failed");

        // Failsafe: if server errors keep blocking commits past the ceiling, commit the
        // already-previewed portion so the buffer cannot grow unboundedly into a huge clip.
        const curCapture = captureRef.current;
        if (
          opts.commitAfter &&
          !stoppingRef.current &&
          curCapture &&
          curCapture.getSegmentDurationMs() >= FAILSAFE_BUFFER_DURATION_MS &&
          segmentTextRef.current.trim() &&
          lastGoodSnapshotSamplesRef.current > 0
        ) {
          commitActiveSegment(lastGoodSnapshotSamplesRef.current, {
            overlapSamples: Math.min(SEGMENT_OVERLAP_SAMPLES, lastGoodSnapshotSamplesRef.current),
          });
        }
      } finally {
        if (abortRef.current === ctrl) {
          abortRef.current = null;
        }
        if (mySession === sessionIdRef.current) {
          inFlightRef.current = false;
        }
      }
    },
    [applySafeSegmentText, commitActiveSegment]
  );

  const pollLiveTick = useCallback(() => {
    if (cancelledRef.current || stoppingRef.current || inFlightRef.current) return;
    const capture = captureRef.current;
    if (!capture) return;

    const now = performance.now();
    const hasLiveText = segmentTextRef.current.trim().length > 0;
    const silenceMs = capture.getSilenceDurationMs(now);
    const durationMs = capture.getSegmentDurationMs();

    // 1. Natural pause (~1.2 s of silence once text is present) commits cleanly with zero overlap.
    if (hasLiveText && silenceMs >= SILENCE_COMMIT_MS) {
      if (capture.hasNewSpeechSinceSnapshot()) {
        void runLiveSnapshot({ commitAfter: true, overlapSamples: 0 });
      } else {
        commitActiveSegment(capture.getSegmentSampleCount(), { overlapSamples: 0 });
      }
      return;
    }

    // 2. Soft cap (~10 s): commit at the first natural breath / micro-pause (~260 ms)
    // so long memos split cleanly between phrases without cutting mid-word.
    if (durationMs >= SOFT_SEGMENT_DURATION_MS && capture.hasSpeech() && silenceMs >= SOFT_PAUSE_COMMIT_MS) {
      if (hasLiveText && !capture.hasNewSpeechSinceSnapshot()) {
        commitActiveSegment(capture.getSegmentSampleCount(), { overlapSamples: 0 });
      } else {
        void runLiveSnapshot({ commitAfter: true, overlapSamples: 0 });
      }
      return;
    }

    // 3. Hard cap (~15 s) for non-stop rapid speech: split at the lowest-energy trough
    // in the trailing 2.5 s window and retain a brief audio overlap + word deduplication.
    if (durationMs >= MAX_SEGMENT_DURATION_MS && capture.hasSpeech()) {
      const totalSamples = capture.getSegmentSampleCount();
      const searchBack = Math.round((SPLIT_SEARCH_WINDOW_MS / 1000) * TARGET_SAMPLE_RATE);
      const minSplit = Math.max(MIN_SNAPSHOT_SAMPLES, totalSamples - searchBack);
      const splitSample = capture.findLowEnergySplitSample(minSplit, totalSamples);
      void runLiveSnapshot({
        commitAfter: true,
        splitSampleCount: splitSample,
        overlapSamples: Math.min(SEGMENT_OVERLAP_SAMPLES, splitSample),
      });
      return;
    }

    // 4. Responsive live preview update whenever new speech has arrived (skipping pure silence).
    if (
      capture.hasSpeech() &&
      capture.hasNewSpeechSinceSnapshot() &&
      capture.getSegmentSampleCount() >= MIN_SNAPSHOT_SAMPLES
    ) {
      void runLiveSnapshot({ commitAfter: false });
    }
  }, [commitActiveSegment, runLiveSnapshot]);

  const cancel = useCallback(() => {
    const wasActive = phaseRef.current !== "idle";
    cancelledRef.current = true;
    stoppingRef.current = false;
    sessionIdRef.current += 1;

    if (abortRef.current) {
      try {
        abortRef.current.abort();
      } catch {
        // ignore
      }
      abortRef.current = null;
    }
    inFlightRef.current = false;

    stopPollingTimer();
    stopMeterAndTimer();

    if (speechRecRef.current) {
      const rec = speechRecRef.current;
      speechRecRef.current = null;
      rec.onresult = null;
      rec.onerror = null;
      rec.onend = null;
      try {
        rec.abort();
      } catch {
        // ignore
      }
    }

    if (captureRef.current) {
      captureRef.current.stop();
      captureRef.current = null;
    }

    const mr = recorderRef.current;
    recorderRef.current = null;
    if (mr) {
      mr.ondataavailable = null;
      mr.onstop = null;
      mr.onerror = null;
      if (mr.state !== "inactive") {
        try {
          mr.stop();
        } catch {
          // ignore
        }
      }
    }
    chunksRef.current = [];
    segmentTextRef.current = "";
    lastGoodSnapshotSamplesRef.current = 0;
    lastCommittedTailRef.current = "";
    pendingOverlapDedupeRef.current = false;
    committedPartsRef.current = [];
    speechTrackerRef.current = createBrowserSpeechTracker();
    speechRestartsRef.current = 0;

    releaseTracks();
    phaseRef.current = "idle";
    setPhase("idle");
    setElapsedSec(0);
    if (wasActive) {
      cbRef.current.onCancel?.();
    }
  }, [releaseTracks, stopMeterAndTimer, stopPollingTimer]);

  const stopAndTranscribe = useCallback(async () => {
    if (phaseRef.current !== "recording" || stoppingRef.current) return;
    cancelledRef.current = false;
    stoppingRef.current = true;
    stopPollingTimer();
    stopMeterAndTimer();

    // Browser SpeechRecognition fallback path
    if (speechRecRef.current) {
      const rec = speechRecRef.current;
      try {
        rec.stop();
      } catch {
        speechRecRef.current = null;
        stoppingRef.current = false;
        phaseRef.current = "idle";
        setPhase("idle");
      }
      return;
    }

    // MediaRecorder legacy fallback path (only when LivePcmCapture wasn't available)
    if (recorderRef.current) {
      const mr = recorderRef.current;
      recorderRef.current = null;
      if (mr.state === "inactive") {
        releaseTracks();
        stoppingRef.current = false;
        phaseRef.current = "idle";
        setPhase("idle");
        return;
      }
      try {
        mr.stop();
      } catch {
        releaseTracks();
        stoppingRef.current = false;
        phaseRef.current = "idle";
        setPhase("idle");
      }
      return;
    }

    // Primary LivePcmCapture path
    const capture = captureRef.current;
    captureRef.current = null;
    const mySession = sessionIdRef.current;

    const alreadyHasPreview = segmentTextRef.current.trim().length > 0;
    // Only re-transcribe on Stop if there is actual untranscribed speech (an in-flight
    // live pass, new speech since the last snapshot, or speech with no preview text yet).
    // Skipping redundant re-decodes during trailing silence makes Stop instant and avoids
    // overwriting accurate preview text with mouse-click noise.
    const needsFinalPass = Boolean(
      capture &&
        capture.hasSpeech() &&
        (inFlightRef.current || capture.hasNewSpeechSinceSnapshot() || !alreadyHasPreview)
    );
    const finalSnap = needsFinalPass && capture ? capture.snapshotWav() : null;

    // Immediately stop audio capture & release microphone so the OS mic indicator turns off at once.
    capture?.stop();
    releaseTracks();

    // Abort any stale interim snapshot request so our single final pass runs immediately.
    if (abortRef.current) {
      try {
        abortRef.current.abort();
      } catch {
        // ignore
      }
      abortRef.current = null;
    }
    inFlightRef.current = false;

    if (finalSnap) {
      phaseRef.current = "transcribing";
      setPhase("transcribing");
      const ctrl = new AbortController();
      abortRef.current = ctrl;
      try {
        const res = await api.transcribeAudio(finalSnap.blob, {
          filename: "dictation.wav",
          signal: ctrl.signal,
        });
        if (!cancelledRef.current && mySession === sessionIdRef.current) {
          const clean = (res.text || "").trim();
          if (clean) {
            applySafeSegmentText(clean, true);
          }
        }
      } catch (err: unknown) {
        if (!isAbortError(err) && !cancelledRef.current && mySession === sessionIdRef.current) {
          cachedStatus = null;
          // Preserve any already-previewed segment text even if the final pass errored.
          cbRef.current.onError?.(err instanceof Error ? err.message : "Voice transcription failed");
        }
      } finally {
        if (abortRef.current === ctrl) {
          abortRef.current = null;
        }
      }
    }

    if (!cancelledRef.current && mySession === sessionIdRef.current) {
      const trailing = segmentTextRef.current.trim();
      if (trailing) {
        committedPartsRef.current.push(trailing);
        cbRef.current.onCommitSegment?.();
      }
      if (!cbRef.current.onLiveTranscript && cbRef.current.onTranscript) {
        const full = committedPartsRef.current.join(" ").trim();
        if (full) cbRef.current.onTranscript(full);
      }
      cbRef.current.onSessionEnd?.();
    }

    if (mySession === sessionIdRef.current) {
      segmentTextRef.current = "";
      lastGoodSnapshotSamplesRef.current = 0;
      lastCommittedTailRef.current = "";
      pendingOverlapDedupeRef.current = false;
      committedPartsRef.current = [];
      stoppingRef.current = false;
      phaseRef.current = "idle";
      if (mountedRef.current) {
        setPhase("idle");
        setElapsedSec(0);
      }
    }
  }, [applySafeSegmentText, releaseTracks, stopMeterAndTimer, stopPollingTimer]);

  const startBrowserSpeechFallback = useCallback((mySession: number): boolean => {
    const SpeechCtor = getBrowserSpeechRecognitionCtor();
    if (!SpeechCtor) return false;

    const attachAndStart = (isRestart: boolean): boolean => {
      if (mySession !== sessionIdRef.current || !mountedRef.current) return false;
      let rec: BrowserSpeechRecognition | null = null;
      try {
        rec = new SpeechCtor();
        rec.continuous = true;
        rec.interimResults = true;
        rec.lang = navigator.language || "en-US";
        speechTrackerRef.current = createBrowserSpeechTracker();

        if (!isRestart) {
          committedPartsRef.current = [];
          segmentTextRef.current = "";
          lastCommittedTailRef.current = "";
          pendingOverlapDedupeRef.current = false;
          cancelledRef.current = false;
          stoppingRef.current = false;
          speechRestartsRef.current = 0;
          speechFatalErrorRef.current = false;
        }

        const activeRec = rec;

        activeRec.onresult = (ev) => {
          if (cancelledRef.current || mySession !== sessionIdRef.current) return;
          const processed = processBrowserSpeechResult(speechTrackerRef.current, ev, {
            isStopping: stoppingRef.current,
          });
          speechTrackerRef.current = processed.nextTracker;

          for (const seg of processed.commitSegments) {
            segmentTextRef.current = seg;
            cbRef.current.onLiveTranscript?.(seg);
            committedPartsRef.current.push(seg);
            lastCommittedTailRef.current = seg;
            cbRef.current.onCommitSegment?.();
            segmentTextRef.current = "";
          }

          if (processed.liveInterim) {
            segmentTextRef.current = processed.liveInterim;
            cbRef.current.onLiveTranscript?.(processed.liveInterim);
          }
        };

        activeRec.onerror = (ev) => {
          if (cancelledRef.current || mySession !== sessionIdRef.current) return;
          const code = ev?.error || "unknown";
          if (FATAL_SPEECH_ERRORS.has(code)) {
            speechFatalErrorRef.current = true;
          }
          if (code !== "no-speech" && code !== "aborted") {
            cbRef.current.onError?.(`Voice input error (${code})`);
          }
        };

        activeRec.onend = () => {
          if (mySession !== sessionIdRef.current) return;
          if (speechRecRef.current === activeRec) {
            speechRecRef.current = null;
          }
          if (cancelledRef.current || !mountedRef.current) {
            stopMeterAndTimer();
            phaseRef.current = "idle";
            if (mountedRef.current) {
              setPhase("idle");
              setElapsedSec(0);
            }
            segmentTextRef.current = "";
            committedPartsRef.current = [];
            stoppingRef.current = false;
            return;
          }

          // Commit any remaining uncommitted preview before restarting or finishing.
          if (segmentTextRef.current.trim()) {
            const trailing = segmentTextRef.current.trim();
            committedPartsRef.current.push(trailing);
            lastCommittedTailRef.current = trailing;
            cbRef.current.onCommitSegment?.();
            segmentTextRef.current = "";
          }

          // Browsers (especially Chrome/Safari) auto-end SpeechRecognition after ~60 s.
          // If the user has NOT clicked Stop and no fatal error occurred, seamlessly restart
          // recognition so long dictations keep going without silently dropping out or losing text.
          if (!stoppingRef.current && !speechFatalErrorRef.current && speechRestartsRef.current < 8) {
            speechRestartsRef.current += 1;
            if (attachAndStart(true)) {
              return;
            }
          }

          stopMeterAndTimer();
          phaseRef.current = "idle";
          if (mountedRef.current) {
            setPhase("idle");
            setElapsedSec(0);
          }
          if (!cbRef.current.onLiveTranscript && cbRef.current.onTranscript) {
            const full = committedPartsRef.current.join(" ").trim();
            if (full) cbRef.current.onTranscript(full);
          }
          cbRef.current.onSessionEnd?.();
          segmentTextRef.current = "";
          committedPartsRef.current = [];
          stoppingRef.current = false;
        };

        speechRecRef.current = activeRec;
        if (!isRestart) {
          cbRef.current.onBeforeStart?.();
        }
        activeRec.start();
        if (!isRestart) {
          phaseRef.current = "recording";
          if (mountedRef.current) {
            setPhase("recording");
          }
          startElapsedTimer();
        }
        return true;
      } catch {
        if (rec) {
          rec.onresult = null;
          rec.onerror = null;
          rec.onend = null;
        }
        if (mySession === sessionIdRef.current) {
          speechRecRef.current = null;
        }
        return false;
      }
    };

    return attachAndStart(false);
  }, [startElapsedTimer, stopMeterAndTimer]);

  const startMediaRecorderFallback = useCallback(
    (stream: MediaStream, mySession: number) => {
      chunksRef.current = [];
      const chosenMime = pickSupportedAudioMime();
      mimeRef.current = chosenMime;

      let mr: MediaRecorder | null = null;
      try {
        try {
          mr = chosenMime ? new MediaRecorder(stream, { mimeType: chosenMime }) : new MediaRecorder(stream);
        } catch {
          mr = new MediaRecorder(stream);
          mimeRef.current = mr.mimeType || "";
        }

        const activeMr = mr;

        activeMr.ondataavailable = (ev) => {
          if (mySession !== sessionIdRef.current) return;
          if (ev.data && ev.data.size > 0) {
            chunksRef.current.push(ev.data);
          }
        };

        activeMr.onerror = () => {
          if (mySession !== sessionIdRef.current) return;
          if (recorderRef.current === activeMr) recorderRef.current = null;
          chunksRef.current = [];
          releaseTracks();
          stopMeterAndTimer();
          stoppingRef.current = false;
          phaseRef.current = "idle";
          if (mountedRef.current) {
            setPhase("idle");
            setElapsedSec(0);
          }
          if (!cancelledRef.current) {
            cbRef.current.onError?.("Audio recording error");
          }
        };

        activeMr.onstop = async () => {
          if (mySession !== sessionIdRef.current) return;
          releaseTracks();
          stopMeterAndTimer();

          const recordedChunks = chunksRef.current;
          chunksRef.current = [];

          if (cancelledRef.current) {
            stoppingRef.current = false;
            phaseRef.current = "idle";
            if (mountedRef.current) {
              setPhase("idle");
              setElapsedSec(0);
            }
            return;
          }

          const rawMime = mimeRef.current || activeMr.mimeType || "audio/webm";
          const rawBlob = new Blob(recordedChunks, { type: rawMime });
          if (rawBlob.size === 0) {
            stoppingRef.current = false;
            phaseRef.current = "idle";
            if (mountedRef.current) {
              setPhase("idle");
              setElapsedSec(0);
            }
            return;
          }

          phaseRef.current = "transcribing";
          if (mountedRef.current) {
            setPhase("transcribing");
          }
          const ctrl = new AbortController();
          abortRef.current = ctrl;
          try {
            const uploadBlob = await convertBlobToMono16kWav(rawBlob);
            if (cancelledRef.current || mySession !== sessionIdRef.current) return;
            const filename = mimeToFilename(uploadBlob.type || rawMime);
            const res = await api.transcribeAudio(uploadBlob, { filename, signal: ctrl.signal });
            if (!cancelledRef.current && mySession === sessionIdRef.current && res.text) {
              if (cbRef.current.onLiveTranscript) {
                cbRef.current.onLiveTranscript(res.text);
                cbRef.current.onCommitSegment?.();
                cbRef.current.onSessionEnd?.();
              } else {
                cbRef.current.onTranscript?.(res.text);
              }
            }
          } catch (err: unknown) {
            if (!isAbortError(err) && !cancelledRef.current && mySession === sessionIdRef.current) {
              cachedStatus = null;
              cbRef.current.onError?.(err instanceof Error ? err.message : "Voice transcription failed");
            }
          } finally {
            if (abortRef.current === ctrl) abortRef.current = null;
            if (mySession === sessionIdRef.current) {
              stoppingRef.current = false;
              phaseRef.current = "idle";
              if (mountedRef.current) {
                setPhase("idle");
                setElapsedSec(0);
              }
            }
          }
        };

        recorderRef.current = activeMr;
        activeMr.start();
        cbRef.current.onBeforeStart?.();
        phaseRef.current = "recording";
        if (mountedRef.current) {
          setPhase("recording");
        }
        startElapsedTimer();
      } catch (err: unknown) {
        if (mr) {
          mr.ondataavailable = null;
          mr.onstop = null;
          mr.onerror = null;
        }
        if (mySession === sessionIdRef.current) {
          recorderRef.current = null;
          chunksRef.current = [];
          stoppingRef.current = false;
          phaseRef.current = "idle";
          if (mountedRef.current) {
            setPhase("idle");
            setElapsedSec(0);
          }
        }
        releaseTracks();
        stopMeterAndTimer();
        cbRef.current.onError?.(
          err instanceof Error ? err.message : "Audio recording is not supported in this browser"
        );
      }
    },
    [releaseTracks, startElapsedTimer, stopMeterAndTimer]
  );

  const start = useCallback(async () => {
    if (disabled || phaseRef.current !== "idle" || isStartingRef.current || !mountedRef.current) return;
    isStartingRef.current = true;
    cbRef.current.onError?.("");
    cancelledRef.current = false;
    stoppingRef.current = false;
    sessionIdRef.current += 1;
    const mySession = sessionIdRef.current;

    const isStale = () =>
      !mountedRef.current || cancelledRef.current || mySession !== sessionIdRef.current;

    try {
      let status = sttStatus ?? (await fetchStatusCached());
      if (isStale()) return;

      // Re-probe if previously downloading or unavailable so the user recovers immediately once ready.
      if (!status.available) {
        status = await fetchStatusCached(true);
        if (isStale()) return;
      }
      setSttStatus(status);

      if (status.state === "downloading") {
        cbRef.current.onError?.(
          status.message || "Voice model is finishing its one-time download — try again in a moment."
        );
        return;
      }

      // If local oMLX is unreachable, gracefully fall back to browser SpeechRecognition if available.
      if (!status.available) {
        const startedFallback = startBrowserSpeechFallback(mySession);
        if (!startedFallback) {
          cbRef.current.onError?.(
            status.message || "Local speech server is unavailable and browser voice input is unsupported"
          );
        }
        return;
      }

      if (!navigator.mediaDevices?.getUserMedia) {
        const startedFallback = startBrowserSpeechFallback(mySession);
        if (!startedFallback) {
          cbRef.current.onError?.("Microphone recording requires HTTPS or localhost");
        }
        return;
      }

      let stream: MediaStream;
      try {
        stream = await navigator.mediaDevices.getUserMedia({
          audio: {
            channelCount: 1,
            echoCancellation: true,
            noiseSuppression: true,
            autoGainControl: true,
          },
        });
      } catch (err: unknown) {
        if (isStale()) return;
        const name = err instanceof DOMException ? err.name : "";
        if (name === "NotAllowedError" || name === "PermissionDeniedError") {
          cbRef.current.onError?.("Microphone permission denied");
        } else if (name === "NotFoundError") {
          cbRef.current.onError?.("No microphone detected");
        } else {
          cbRef.current.onError?.(err instanceof Error ? err.message : "Could not access microphone");
        }
        return;
      }

      // If unmounted or cancelled while awaiting microphone permission, immediately stop tracks!
      if (isStale()) {
        for (const track of stream.getTracks()) {
          try {
            track.stop();
          } catch {
            // ignore
          }
        }
        return;
      }

      streamRef.current = stream;
      for (const track of stream.getTracks()) {
        track.onended = () => {
          if (
            phaseRef.current === "recording" &&
            !stoppingRef.current &&
            !cancelledRef.current &&
            mySession === sessionIdRef.current
          ) {
            cbRef.current.onError?.("Microphone disconnected");
            void stopAndTranscribe();
          }
        };
      }

      segmentTextRef.current = "";
      lastGoodSnapshotSamplesRef.current = 0;
      lastCommittedTailRef.current = "";
      pendingOverlapDedupeRef.current = false;
      committedPartsRef.current = [];
      inFlightRef.current = false;

      try {
        const capture = new LivePcmCapture(stream);
        cbRef.current.onBeforeStart?.();
        captureRef.current = capture;
        phaseRef.current = "recording";
        setPhase("recording");
        startElapsedTimer();
        startLevelMeterFromAnalyser(capture.getAnalyser());
        pollTimerRef.current = window.setInterval(pollLiveTick, LIVE_CADENCE_MS);
      } catch {
        // Fallback to MediaRecorder if Web Audio PCM capture is unavailable
        if (typeof MediaRecorder !== "undefined") {
          startMediaRecorderFallback(stream, mySession);
        } else {
          releaseTracks();
          cbRef.current.onError?.("Browser audio capture is not supported");
        }
      }
    } finally {
      isStartingRef.current = false;
    }
  }, [
    disabled,
    pollLiveTick,
    releaseTracks,
    startBrowserSpeechFallback,
    startElapsedTimer,
    startLevelMeterFromAnalyser,
    startMediaRecorderFallback,
    stopAndTranscribe,
    sttStatus,
  ]);

  const toggle = useCallback(() => {
    if (phaseRef.current === "idle") {
      void start();
    } else if (phaseRef.current === "recording") {
      void stopAndTranscribe();
    }
  }, [start, stopAndTranscribe]);

  useImperativeHandle(
    ref,
    () => ({
      toggle,
      cancel,
      isRecording: () => phaseRef.current === "recording" || phaseRef.current === "transcribing",
    }),
    [toggle, cancel]
  );

  // Notify parent composer whenever dictation phase transitions so input boxes reflect active state.
  useEffect(() => {
    if (notifiedPhaseRef.current !== phase) {
      notifiedPhaseRef.current = phase;
      cbRef.current.onPhaseChange?.(phase);
    }
  }, [phase]);

  // Esc cancels active recording (or final pass) from anywhere and reverts session text cleanly.
  // Use capture phase + stopImmediatePropagation so Escape cancels dictation without closing parent drawers.
  useEffect(() => {
    if (phase === "idle") return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopImmediatePropagation();
        cancel();
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [phase, cancel]);

  // Always release mic tracks, abort in-flight HTTP, and free audio resources on unmount.
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      cancelledRef.current = true;
      sessionIdRef.current += 1;
      try {
        abortRef.current?.abort();
      } catch {
        // ignore
      }
      abortRef.current = null;
      stopPollingTimer();
      stopMeterAndTimer();
      if (speechRecRef.current) {
        const rec = speechRecRef.current;
        speechRecRef.current = null;
        rec.onresult = null;
        rec.onerror = null;
        rec.onend = null;
        try {
          rec.abort();
        } catch {
          // ignore
        }
      }
      if (captureRef.current) {
        captureRef.current.stop();
        captureRef.current = null;
      }
      if (recorderRef.current) {
        const mr = recorderRef.current;
        recorderRef.current = null;
        mr.ondataavailable = null;
        mr.onstop = null;
        mr.onerror = null;
        if (mr.state !== "inactive") {
          try {
            mr.stop();
          } catch {
            // ignore
          }
        }
      }
      releaseTracks();
      if (notifiedPhaseRef.current !== "idle") {
        notifiedPhaseRef.current = "idle";
        cbRef.current.onPhaseChange?.("idle");
      }
    };
  }, [releaseTracks, stopMeterAndTimer, stopPollingTimer]);

  if (phase === "recording") {
    return (
      <div
        className={`inline-flex items-center gap-1.5 rounded-md border border-rose-500/40 bg-rose-500/10 px-2 ${
          compact ? "h-[34px]" : "h-[28px]"
        } text-xs text-rose-200 select-none shrink-0`}
        role="status"
        aria-live="polite"
      >
        <span className="w-1.5 h-1.5 rounded-full bg-rose-500 animate-pulse shrink-0" />
        <span className="inline-flex items-center gap-[2px] h-3" aria-hidden="true">
          <span
            ref={bar0Ref}
            className="w-[2px] h-3 rounded-full bg-rose-400/90 origin-center transition-none"
            style={{ transform: "scaleY(0.25)" }}
          />
          <span
            ref={bar1Ref}
            className="w-[2px] h-3 rounded-full bg-rose-300 origin-center transition-none"
            style={{ transform: "scaleY(0.35)" }}
          />
          <span
            ref={bar2Ref}
            className="w-[2px] h-3 rounded-full bg-rose-400/90 origin-center transition-none"
            style={{ transform: "scaleY(0.25)" }}
          />
        </span>
        <span className="font-mono text-[11px] tabular-nums text-rose-200/90 min-w-[28px]">
          {formatElapsed(elapsedSec)}
        </span>
        <button
          type="button"
          onClick={() => void stopAndTranscribe()}
          className="inline-flex items-center justify-center rounded p-0.5 text-rose-200 hover:bg-rose-500/25 hover:text-white transition"
          title="Stop & finish dictation (Alt+Space)"
          aria-label="Stop recording and finish dictation"
        >
          <Square className="w-3 h-3 fill-current" />
        </button>
        <button
          type="button"
          onClick={cancel}
          className="inline-flex items-center justify-center rounded p-0.5 text-zinc-400 hover:bg-zinc-800/80 hover:text-zinc-100 transition"
          title="Cancel recording and revert (Esc)"
          aria-label="Cancel recording"
        >
          <X className="w-3 h-3" />
        </button>
      </div>
    );
  }

  if (phase === "transcribing") {
    return (
      <div
        className={`inline-flex items-center gap-1.5 rounded-md border border-zinc-700/80 bg-zinc-900 px-2 ${
          compact ? "h-[34px]" : "h-[28px]"
        } text-[11px] text-zinc-400 select-none shrink-0`}
        role="status"
        aria-live="polite"
      >
        <Loader2 className="w-3 h-3 animate-spin text-zinc-300 shrink-0" />
        <span>Finalizing…</span>
        <button
          type="button"
          onClick={cancel}
          className="inline-flex items-center justify-center rounded p-0.5 text-zinc-400 hover:bg-zinc-800/80 hover:text-zinc-100 transition"
          title="Cancel transcription (Esc)"
          aria-label="Cancel transcription"
        >
          <X className="w-3 h-3" />
        </button>
      </div>
    );
  }

  const tooltip =
    sttStatus?.state === "downloading"
      ? sttStatus.message || "Voice model is finishing its one-time download — try again in a moment."
      : sttStatus?.available
        ? `Live dictation via ${sttStatus.model} (Alt+Space)`
        : getBrowserSpeechRecognitionCtor()
          ? "Dictate via browser speech recognition (Alt+Space)"
          : "Voice dictation (Alt+Space)";

  return (
    <button
      type="button"
      onMouseDown={(e) => e.preventDefault()}
      onClick={() => void start()}
      disabled={disabled}
      className={`inline-flex items-center justify-center rounded-md border border-zinc-800 bg-zinc-900 ${
        compact ? "h-[34px] w-[34px]" : "h-[28px] w-[28px]"
      } text-zinc-400 hover:text-zinc-200 hover:border-zinc-700 disabled:opacity-40 disabled:cursor-not-allowed transition shrink-0`}
      title={tooltip}
      aria-label="Start voice dictation"
    >
      <Mic className="w-3.5 h-3.5" />
    </button>
  );
});
