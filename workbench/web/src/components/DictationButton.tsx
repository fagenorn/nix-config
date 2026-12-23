import { forwardRef, useCallback, useEffect, useImperativeHandle, useRef, useState } from "react";
import { Loader2, Mic, Square, X } from "lucide-react";
import { api } from "../api";
import {
  type BrowserSpeechRecognition,
  convertBlobToMono16kWav,
  getAudioContextCtor,
  getBrowserSpeechRecognitionCtor,
  mimeToFilename,
  pickSupportedAudioMime,
} from "../audio/voiceCapture";
import type { TranscribeStatus } from "../types";

export interface DictationHandle {
  toggle: () => void;
  cancel: () => void;
  isRecording: () => boolean;
}

interface Props {
  onBeforeStart?: () => void;
  onTranscript: (text: string) => void;
  onError?: (message: string) => void;
  disabled?: boolean;
  compact?: boolean;
}

type Phase = "idle" | "recording" | "transcribing";

// Shared short-TTL status probe so multiple composers don't repeat /api/transcribe/status on mount.
let cachedStatus: { value: TranscribeStatus; at: number } | null = null;
let inflightStatus: Promise<TranscribeStatus> | null = null;
const STATUS_TTL_MS = 30_000;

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
        const fallback: TranscribeStatus = { available: false, provider: "omlx", model: "parakeet-v3" };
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

export const DictationButton = forwardRef<DictationHandle, Props>(function DictationButton(
  { onBeforeStart, onTranscript, onError, disabled = false, compact = false },
  ref
) {
  const [phase, setPhase] = useState<Phase>("idle");
  const [elapsedSec, setElapsedSec] = useState(0);
  const [sttStatus, setSttStatus] = useState<TranscribeStatus | null>(cachedStatus?.value ?? null);

  const phaseRef = useRef<Phase>("idle");
  phaseRef.current = phase;

  const streamRef = useRef<MediaStream | null>(null);
  const recorderRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<BlobPart[]>([]);
  const mimeRef = useRef<string>("");
  const audioCtxRef = useRef<AudioContext | null>(null);
  const rafRef = useRef<number | null>(null);
  const timerRef = useRef<number | null>(null);
  const cancelledRef = useRef(false);
  const speechRecRef = useRef<BrowserSpeechRecognition | null>(null);
  const speechPartsRef = useRef<string[]>([]);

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

  const stopMeterAndTimer = useCallback(() => {
    if (rafRef.current !== null) {
      cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
    }
    if (timerRef.current !== null) {
      window.clearInterval(timerRef.current);
      timerRef.current = null;
    }
    if (audioCtxRef.current) {
      audioCtxRef.current.close().catch(() => {});
      audioCtxRef.current = null;
    }
  }, []);

  const releaseTracks = useCallback(() => {
    const stream = streamRef.current;
    streamRef.current = null;
    if (stream) {
      for (const track of stream.getTracks()) {
        try {
          track.stop();
        } catch {
          // ignore
        }
      }
    }
  }, []);

  const startLevelMeter = useCallback((stream: MediaStream) => {
    const Ctor = getAudioContextCtor();
    if (!Ctor) return;
    try {
      const ctx = new Ctor();
      audioCtxRef.current = ctx;
      const source = ctx.createMediaStreamSource(stream);
      const analyser = ctx.createAnalyser();
      analyser.fftSize = 256;
      analyser.smoothingTimeConstant = 0.72;
      source.connect(analyser);

      const data = new Uint8Array(analyser.fftSize);
      const weights = [0.68, 1.0, 0.78];

      const tick = () => {
        if (!audioCtxRef.current) return;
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

  const cancel = useCallback(() => {
    cancelledRef.current = true;
    stopMeterAndTimer();

    if (speechRecRef.current) {
      const rec = speechRecRef.current;
      speechRecRef.current = null;
      speechPartsRef.current = [];
      try {
        rec.abort();
      } catch {
        // ignore
      }
    }

    const mr = recorderRef.current;
    recorderRef.current = null;
    if (mr && mr.state !== "inactive") {
      try {
        mr.stop();
      } catch {
        // ignore
      }
    }
    chunksRef.current = [];
    releaseTracks();
    setPhase("idle");
    setElapsedSec(0);
  }, [releaseTracks, stopMeterAndTimer]);

  const stopAndTranscribe = useCallback(() => {
    if (phaseRef.current !== "recording") return;
    cancelledRef.current = false;
    stopMeterAndTimer();

    if (speechRecRef.current) {
      const rec = speechRecRef.current;
      try {
        rec.stop();
      } catch {
        speechRecRef.current = null;
        setPhase("idle");
      }
      return;
    }

    const mr = recorderRef.current;
    recorderRef.current = null;
    if (!mr || mr.state === "inactive") {
      releaseTracks();
      setPhase("idle");
      return;
    }
    // Stopping MediaRecorder fires its onstop handler, where we immediately release tracks and upload.
    try {
      mr.stop();
    } catch {
      releaseTracks();
      setPhase("idle");
    }
  }, [releaseTracks, stopMeterAndTimer]);

  const startBrowserSpeechFallback = useCallback((): boolean => {
    const SpeechCtor = getBrowserSpeechRecognitionCtor();
    if (!SpeechCtor) return false;

    try {
      const rec = new SpeechCtor();
      rec.continuous = true;
      rec.interimResults = false;
      rec.lang = navigator.language || "en-US";
      speechPartsRef.current = [];
      cancelledRef.current = false;

      rec.onresult = (ev) => {
        for (let i = ev.resultIndex; i < ev.results.length; i += 1) {
          const item = ev.results[i];
          if (item && item.isFinal && item[0]?.transcript) {
            speechPartsRef.current.push(item[0].transcript.trim());
          }
        }
      };

      rec.onerror = (ev) => {
        if (cancelledRef.current) return;
        const code = ev?.error || "unknown";
        if (code !== "no-speech" && code !== "aborted") {
          onError?.(`Voice input error (${code})`);
        }
      };

      rec.onend = () => {
        speechRecRef.current = null;
        stopMeterAndTimer();
        setPhase("idle");
        setElapsedSec(0);
        if (!cancelledRef.current) {
          const text = speechPartsRef.current.join(" ").trim();
          if (text) onTranscript(text);
        }
        speechPartsRef.current = [];
      };

      speechRecRef.current = rec;
      rec.start();
      setPhase("recording");
      startElapsedTimer();
      return true;
    } catch {
      return false;
    }
  }, [onError, onTranscript, startElapsedTimer, stopMeterAndTimer]);

  const start = useCallback(async () => {
    if (disabled || phaseRef.current !== "idle") return;
    onBeforeStart?.();
    onError?.("");
    cancelledRef.current = false;

    const status = sttStatus ?? (await fetchStatusCached());
    setSttStatus(status);

    // If local oMLX is unreachable, gracefully fall back to browser SpeechRecognition if available.
    if (!status.available) {
      const startedFallback = startBrowserSpeechFallback();
      if (!startedFallback) {
        onError?.("Local speech server is unavailable and browser voice input is unsupported");
      }
      return;
    }

    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
      const startedFallback = startBrowserSpeechFallback();
      if (!startedFallback) {
        onError?.("Microphone recording requires HTTPS or localhost");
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
      const name = err instanceof DOMException ? err.name : "";
      if (name === "NotAllowedError" || name === "PermissionDeniedError") {
        onError?.("Microphone permission denied");
      } else if (name === "NotFoundError") {
        onError?.("No microphone detected");
      } else {
        onError?.(err instanceof Error ? err.message : "Could not access microphone");
      }
      return;
    }

    streamRef.current = stream;
    chunksRef.current = [];
    const chosenMime = pickSupportedAudioMime();
    mimeRef.current = chosenMime;

    let mr: MediaRecorder;
    try {
      mr = chosenMime ? new MediaRecorder(stream, { mimeType: chosenMime }) : new MediaRecorder(stream);
    } catch {
      mr = new MediaRecorder(stream);
      mimeRef.current = mr.mimeType || "";
    }

    mr.ondataavailable = (ev) => {
      if (ev.data && ev.data.size > 0) {
        chunksRef.current.push(ev.data);
      }
    };

    mr.onstop = async () => {
      // Turn off the OS/browser mic indicator instantaneously before encoding/uploading.
      releaseTracks();
      stopMeterAndTimer();

      const recordedChunks = chunksRef.current;
      chunksRef.current = [];

      if (cancelledRef.current) {
        setPhase("idle");
        setElapsedSec(0);
        return;
      }

      const rawMime = mimeRef.current || mr.mimeType || "audio/webm";
      const rawBlob = new Blob(recordedChunks, { type: rawMime });
      if (rawBlob.size === 0) {
        setPhase("idle");
        setElapsedSec(0);
        return;
      }

      setPhase("transcribing");
      try {
        // Encode to tiny 16 kHz mono WAV in browser (~2ms) so server skips ffmpeg completely.
        const uploadBlob = await convertBlobToMono16kWav(rawBlob);
        const filename = mimeToFilename(uploadBlob.type || rawMime);
        const res = await api.transcribeAudio(uploadBlob, { filename });
        if (res.text) {
          onTranscript(res.text);
        }
      } catch (err: unknown) {
        // Invalidate cached status if server was unreachable so next press can re-probe/fallback.
        cachedStatus = null;
        onError?.(err instanceof Error ? err.message : "Voice transcription failed");
      } finally {
        setPhase("idle");
        setElapsedSec(0);
      }
    };

    recorderRef.current = mr;
    mr.start();
    setPhase("recording");
    startElapsedTimer();
    startLevelMeter(stream);
  }, [
    disabled,
    onBeforeStart,
    onError,
    onTranscript,
    releaseTracks,
    startBrowserSpeechFallback,
    startElapsedTimer,
    startLevelMeter,
    stopMeterAndTimer,
    sttStatus,
  ]);

  const toggle = useCallback(() => {
    if (phaseRef.current === "idle") {
      void start();
    } else if (phaseRef.current === "recording") {
      stopAndTranscribe();
    }
  }, [start, stopAndTranscribe]);

  useImperativeHandle(
    ref,
    () => ({
      toggle,
      cancel,
      isRecording: () => phaseRef.current === "recording",
    }),
    [toggle, cancel]
  );

  // Esc cancels active recording from anywhere without inserting anything.
  useEffect(() => {
    if (phase !== "recording") return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        cancel();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [phase, cancel]);

  // Always release mic tracks & audio resources on unmount.
  useEffect(() => {
    return () => {
      cancelledRef.current = true;
      stopMeterAndTimer();
      if (speechRecRef.current) {
        try {
          speechRecRef.current.abort();
        } catch {
          // ignore
        }
        speechRecRef.current = null;
      }
      if (recorderRef.current && recorderRef.current.state !== "inactive") {
        try {
          recorderRef.current.stop();
        } catch {
          // ignore
        }
      }
      recorderRef.current = null;
      releaseTracks();
    };
  }, [releaseTracks, stopMeterAndTimer]);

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
          onClick={stopAndTranscribe}
          className="inline-flex items-center justify-center rounded p-0.5 text-rose-200 hover:bg-rose-500/25 hover:text-white transition"
          title="Stop & transcribe (Alt+Space)"
          aria-label="Stop recording and transcribe"
        >
          <Square className="w-3 h-3 fill-current" />
        </button>
        <button
          type="button"
          onClick={cancel}
          className="inline-flex items-center justify-center rounded p-0.5 text-zinc-400 hover:bg-zinc-800/80 hover:text-zinc-100 transition"
          title="Cancel recording (Esc)"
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
        <span>Transcribing…</span>
      </div>
    );
  }

  const tooltip = sttStatus?.available
    ? `Dictate locally via ${sttStatus.model} (Alt+Space)`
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
