/**
 * Low-latency browser audio helpers for local oMLX Parakeet v3 live voice dictation.
 *
 * Continuously captures 16 kHz mono PCM samples in memory so live snapshots can be
 * encoded into raw 16-bit PCM WAV in <1 ms (zero ffmpeg overhead) and streamed
 * incrementally into the composer while the user speaks.
 */

export const TARGET_SAMPLE_RATE = 16000;
export const DEFAULT_SPEECH_RMS_THRESHOLD = 0.012;
export const DEFAULT_PRE_ROLL_MS = 350;

const PREFERRED_MIMES = [
  "audio/webm;codecs=opus",
  "audio/webm",
  "audio/mp4;codecs=mp4a.40.2",
  "audio/mp4",
  "audio/ogg;codecs=opus",
];

export function pickSupportedAudioMime(): string {
  if (typeof MediaRecorder === "undefined" || typeof MediaRecorder.isTypeSupported !== "function") {
    return "";
  }
  for (const mime of PREFERRED_MIMES) {
    try {
      if (MediaRecorder.isTypeSupported(mime)) return mime;
    } catch {
      // ignore browser quirks
    }
  }
  return "";
}

export function mimeToFilename(mime: string): string {
  const base = (mime || "").split(";")[0].trim().toLowerCase();
  if (base === "audio/wav" || base === "audio/x-wav") return "dictation.wav";
  if (base === "audio/mp4" || base === "audio/m4a") return "dictation.m4a";
  if (base === "audio/ogg") return "dictation.ogg";
  return "dictation.webm";
}

function writeAscii(view: DataView, offset: number, text: string): void {
  for (let i = 0; i < text.length; i += 1) {
    view.setUint8(offset + i, text.charCodeAt(i));
  }
}

/** Fast box/linear resample from srcRate to 16 kHz mono Float32Array. */
export function resampleTo16k(mono: Float32Array, srcRate: number): Float32Array {
  const srcLen = mono.length;
  if (srcLen === 0) return new Float32Array(0);
  const dstRate = TARGET_SAMPLE_RATE;
  if (srcRate === dstRate) {
    // Copy so callers owning reusable Web Audio input buffers don't mutate retained chunks.
    return new Float32Array(mono);
  }
  const ratio = srcRate / dstRate;
  const dstLen = Math.max(1, Math.round(srcLen / ratio));
  const samples = new Float32Array(dstLen);
  if (ratio > 1) {
    for (let i = 0; i < dstLen; i += 1) {
      const start = Math.floor(i * ratio);
      const end = Math.min(srcLen, Math.max(start + 1, Math.floor((i + 1) * ratio)));
      let sum = 0;
      for (let j = start; j < end; j += 1) {
        sum += mono[j];
      }
      samples[i] = sum / (end - start);
    }
  } else {
    for (let i = 0; i < dstLen; i += 1) {
      const pos = i * ratio;
      const idx = Math.floor(pos);
      const frac = pos - idx;
      const a = mono[Math.min(idx, srcLen - 1)];
      const b = mono[Math.min(idx + 1, srcLen - 1)];
      samples[i] = a + (b - a) * frac;
    }
  }
  return samples;
}

/** Encode one or more 16 kHz mono Float32 PCM chunks into a 16-bit PCM WAV Blob. */
export function encodePcmChunksToWav(chunks: Float32Array[], totalSamples: number): Blob {
  const dstRate = TARGET_SAMPLE_RATE;
  const dataByteLen = totalSamples * 2;
  const arrayBuffer = new ArrayBuffer(44 + dataByteLen);
  const view = new DataView(arrayBuffer);

  writeAscii(view, 0, "RIFF");
  view.setUint32(4, 36 + dataByteLen, true);
  writeAscii(view, 8, "WAVE");
  writeAscii(view, 12, "fmt ");
  view.setUint32(16, 16, true); // PCM chunk size
  view.setUint16(20, 1, true); // PCM format
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, dstRate, true);
  view.setUint32(28, dstRate * 2, true); // byte rate
  view.setUint16(32, 2, true); // block align
  view.setUint16(34, 16, true); // bits per sample
  writeAscii(view, 36, "data");
  view.setUint32(40, dataByteLen, true);

  let offset = 44;
  let remaining = totalSamples;
  for (let c = 0; c < chunks.length && remaining > 0; c += 1) {
    const chunk = chunks[c];
    const limit = Math.min(chunk.length, remaining);
    for (let i = 0; i < limit; i += 1) {
      const clamped = Math.max(-1, Math.min(1, chunk[i]));
      view.setInt16(offset, clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff, true);
      offset += 2;
    }
    remaining -= limit;
  }

  return new Blob([arrayBuffer], { type: "audio/wav" });
}

/** Downmix and resample an AudioBuffer to 16 kHz mono 16-bit PCM WAV. */
export function encodeMono16kWav(buffer: AudioBuffer): Blob {
  const numChannels = Math.max(1, buffer.numberOfChannels);
  const srcLen = buffer.length;

  let mono: Float32Array;
  if (numChannels === 1) {
    mono = buffer.getChannelData(0);
  } else {
    mono = new Float32Array(srcLen);
    const inv = 1 / numChannels;
    for (let ch = 0; ch < numChannels; ch += 1) {
      const data = buffer.getChannelData(ch);
      for (let i = 0; i < srcLen; i += 1) {
        mono[i] += data[i] * inv;
      }
    }
  }

  const samples = resampleTo16k(mono, buffer.sampleRate);
  return encodePcmChunksToWav([samples], samples.length);
}

type AudioContextCtor = typeof AudioContext;

export function getAudioContextCtor(): AudioContextCtor | null {
  const w = window as unknown as { AudioContext?: AudioContextCtor; webkitAudioContext?: AudioContextCtor };
  return w.AudioContext || w.webkitAudioContext || null;
}

/**
 * Try converting a recorded browser Blob into 16 kHz mono WAV in memory.
 * Falls back to the original Blob if decodeAudioData fails on a given codec,
 * allowing the server's ffmpeg fallback to handle it transparently.
 */
export async function convertBlobToMono16kWav(blob: Blob): Promise<Blob> {
  const Ctor = getAudioContextCtor();
  if (!Ctor) return blob;
  let ctx: AudioContext | null = null;
  try {
    const raw = await blob.arrayBuffer();
    if (!raw.byteLength) return blob;
    ctx = new Ctor();
    const decoded = await ctx.decodeAudioData(raw.slice(0));
    return encodeMono16kWav(decoded);
  } catch {
    return blob;
  } finally {
    if (ctx) {
      ctx.close().catch(() => {});
    }
  }
}

function computeRms(samples: Float32Array): number {
  if (samples.length === 0) return 0;
  let sumSq = 0;
  for (let i = 0; i < samples.length; i += 1) {
    const v = samples[i];
    sumSq += v * v;
  }
  return Math.sqrt(sumSq / samples.length);
}

export interface LivePcmCaptureOptions {
  speechRmsThreshold?: number;
  preRollMs?: number;
}

/**
 * Continuous 16 kHz mono PCM microphone capture with rolling pre-roll,
 * voice activity tracking, zero-loss segment trimming, and shared AnalyserNode
 * for ref-driven level metering.
 */
export class LivePcmCapture {
  private ctx: AudioContext | null = null;
  private source: MediaStreamAudioSourceNode | null = null;
  private analyser: AnalyserNode | null = null;
  private processor: ScriptProcessorNode | null = null;
  private silentGain: GainNode | null = null;

  private chunks: Float32Array[] = [];
  private totalSamples = 0;
  private lastSnapshotSamples = 0;
  private segmentHasSpeech = false;
  private speechSinceSnapshot = false;
  private lastSpeechAtMs = 0;
  private stopped = false;

  private readonly speechRmsThreshold: number;
  private readonly preRollSamples: number;

  constructor(stream: MediaStream, opts: LivePcmCaptureOptions = {}) {
    const Ctor = getAudioContextCtor();
    if (!Ctor) {
      throw new Error("Web Audio API is not available in this browser");
    }
    this.speechRmsThreshold = opts.speechRmsThreshold ?? DEFAULT_SPEECH_RMS_THRESHOLD;
    this.preRollSamples = Math.round(((opts.preRollMs ?? DEFAULT_PRE_ROLL_MS) / 1000) * TARGET_SAMPLE_RATE);

    let ctx: AudioContext;
    try {
      ctx = new Ctor({ sampleRate: TARGET_SAMPLE_RATE });
    } catch {
      ctx = new Ctor();
    }
    this.ctx = ctx;

    const source = ctx.createMediaStreamSource(stream);
    this.source = source;

    const analyser = ctx.createAnalyser();
    analyser.fftSize = 256;
    analyser.smoothingTimeConstant = 0.72;
    this.analyser = analyser;

    // 2048 frames gives ~42 ms ticks at 48 kHz or ~128 ms ticks at 16 kHz.
    const processor = ctx.createScriptProcessor(2048, 1, 1);
    this.processor = processor;

    const silentGain = ctx.createGain();
    silentGain.gain.value = 0;
    this.silentGain = silentGain;

    processor.onaudioprocess = (ev: AudioProcessingEvent) => {
      if (this.stopped) return;
      const input = ev.inputBuffer.getChannelData(0);
      if (!input || input.length === 0) return;
      const resampled = resampleTo16k(input, ev.inputBuffer.sampleRate || ctx.sampleRate);
      if (resampled.length === 0) return;

      const rms = computeRms(resampled);
      this.chunks.push(resampled);
      this.totalSamples += resampled.length;

      if (rms >= this.speechRmsThreshold) {
        this.segmentHasSpeech = true;
        this.speechSinceSnapshot = true;
        this.lastSpeechAtMs = performance.now();
      } else if (!this.segmentHasSpeech && this.totalSamples > this.preRollSamples) {
        this.trimLeadingSamples(this.totalSamples - this.preRollSamples);
      }
    };

    source.connect(analyser);
    source.connect(processor);
    processor.connect(silentGain);
    silentGain.connect(ctx.destination);

    if (ctx.state === "suspended") {
      ctx.resume().catch(() => {});
    }
  }

  private trimLeadingSamples(toDrop: number): void {
    let remaining = Math.min(toDrop, this.totalSamples);
    while (remaining > 0 && this.chunks.length > 0) {
      const first = this.chunks[0];
      if (first.length <= remaining) {
        this.chunks.shift();
        this.totalSamples -= first.length;
        remaining -= first.length;
      } else {
        this.chunks[0] = first.subarray(remaining);
        this.totalSamples -= remaining;
        remaining = 0;
      }
    }
    this.lastSnapshotSamples = Math.max(0, this.lastSnapshotSamples - toDrop);
  }

  getAnalyser(): AnalyserNode | null {
    return this.analyser;
  }

  getSegmentSampleCount(): number {
    return this.totalSamples;
  }

  getSegmentDurationMs(): number {
    return (this.totalSamples / TARGET_SAMPLE_RATE) * 1000;
  }

  hasSpeech(): boolean {
    return this.segmentHasSpeech;
  }

  hasNewSpeechSinceSnapshot(): boolean {
    return this.speechSinceSnapshot;
  }

  getSamplesSinceLastSnapshot(): number {
    return Math.max(0, this.totalSamples - this.lastSnapshotSamples);
  }

  getSilenceDurationMs(now = performance.now()): number {
    if (!this.segmentHasSpeech || this.lastSpeechAtMs <= 0) return 0;
    return Math.max(0, now - this.lastSpeechAtMs);
  }

  /** Snapshot the current active segment into a 16 kHz mono WAV Blob. */
  snapshotWav(): { blob: Blob; sampleCount: number } | null {
    if (this.totalSamples <= 0) return null;
    const count = this.totalSamples;
    const blob = encodePcmChunksToWav(this.chunks, count);
    this.lastSnapshotSamples = count;
    this.speechSinceSnapshot = false;
    return { blob, sampleCount: count };
  }

  /**
   * Drop the first `sampleCount` samples after a segment commit while preserving
   * any new speech captured during the in-flight HTTP request.
   */
  consumeSamples(sampleCount: number): void {
    const drop = Math.max(0, Math.min(sampleCount, this.totalSamples));
    if (drop > 0) {
      this.trimLeadingSamples(drop);
    }
    this.lastSnapshotSamples = 0;
    // Check whether retained tail samples already contain speech for the next segment.
    let tailHasSpeech = false;
    for (let i = 0; i < this.chunks.length; i += 1) {
      if (computeRms(this.chunks[i]) >= this.speechRmsThreshold) {
        tailHasSpeech = true;
        break;
      }
    }
    this.segmentHasSpeech = tailHasSpeech;
    this.speechSinceSnapshot = tailHasSpeech;
    this.lastSpeechAtMs = tailHasSpeech ? performance.now() : 0;
  }

  resetSegment(): void {
    this.chunks = [];
    this.totalSamples = 0;
    this.lastSnapshotSamples = 0;
    this.segmentHasSpeech = false;
    this.speechSinceSnapshot = false;
    this.lastSpeechAtMs = 0;
  }

  stop(): void {
    if (this.stopped) return;
    this.stopped = true;
    try {
      if (this.processor) {
        this.processor.onaudioprocess = null;
        this.processor.disconnect();
      }
    } catch {
      // ignore
    }
    try {
      this.silentGain?.disconnect();
    } catch {
      // ignore
    }
    try {
      this.analyser?.disconnect();
    } catch {
      // ignore
    }
    try {
      this.source?.disconnect();
    } catch {
      // ignore
    }
    const ctx = this.ctx;
    this.ctx = null;
    this.source = null;
    this.analyser = null;
    this.processor = null;
    this.silentGain = null;
    if (ctx) {
      ctx.close().catch(() => {});
    }
  }
}

/**
 * Splice dictated text at [selectionStart, selectionEnd] with smart spacing
 * so multi-sentence dictation, appending, and mid-sentence insertion stay clean.
 */
export function spliceTranscript(
  currentValue: string,
  selectionStart: number,
  selectionEnd: number,
  transcript: string
): { nextValue: string; nextCursor: number } {
  const clean = transcript.trim();
  if (!clean) {
    const clamped = Math.max(0, Math.min(selectionEnd, currentValue.length));
    return { nextValue: currentValue, nextCursor: clamped };
  }

  const start = Math.max(0, Math.min(selectionStart, currentValue.length));
  const end = Math.max(start, Math.min(selectionEnd, currentValue.length));
  const before = currentValue.slice(0, start);
  const after = currentValue.slice(end);

  const needSpaceBefore =
    before.length > 0 && !/[\s([{"'`]$/.test(before) && !/^[,.;:!?)\]}]/.test(clean);
  const needSpaceAfter = after.length > 0 && !/^[\s,.;:!?)\]}'"`]/.test(after);

  const prefix = needSpaceBefore ? " " : "";
  const suffix = needSpaceAfter ? " " : "";
  const nextValue = before + prefix + clean + suffix + after;
  const nextCursor = before.length + prefix.length + clean.length;
  return { nextValue, nextCursor };
}

/**
 * Tracks a live streaming dictation session's range inside an editable input/textarea
 * so live words update cleanly in place, long segments commit seamlessly, manual user
 * edits before/after the range stay intact, and Cancel reverts only the dictated text.
 */
export interface LiveDictationSession {
  replacedText: string;
  sessionStart: number;
  sessionEnd: number;
  liveStart: number;
  liveEnd: number;
  lastCursor: number;
}

export function createDictationSession(
  currentValue: string,
  selectionStart: number,
  selectionEnd: number
): LiveDictationSession {
  const start = Math.max(0, Math.min(selectionStart, currentValue.length));
  const end = Math.max(start, Math.min(selectionEnd, currentValue.length));
  return {
    replacedText: currentValue.slice(start, end),
    sessionStart: start,
    sessionEnd: end,
    liveStart: start,
    liveEnd: end,
    lastCursor: end,
  };
}

export function applyLiveSegment(
  currentValue: string,
  session: LiveDictationSession,
  liveText: string
): { nextValue: string; nextSession: LiveDictationSession; nextCursor: number } {
  const clean = liveText.trim();
  if (!clean) {
    return { nextValue: currentValue, nextSession: session, nextCursor: session.lastCursor };
  }

  const liveStart = Math.max(0, Math.min(session.liveStart, currentValue.length));
  const liveEnd = Math.max(liveStart, Math.min(session.liveEnd, currentValue.length));
  const before = currentValue.slice(0, liveStart);
  const after = currentValue.slice(liveEnd);

  const needSpaceBefore =
    before.length > 0 && !/[\s([{"'`]$/.test(before) && !/^[,.;:!?)\]}]/.test(clean);
  const needSpaceAfter = after.length > 0 && !/^[\s,.;:!?)\]}'"`]/.test(after);

  const prefix = needSpaceBefore ? " " : "";
  const suffix = needSpaceAfter ? " " : "";
  const inserted = prefix + clean + suffix;
  const nextValue = before + inserted + after;

  const newLiveEnd = liveStart + inserted.length;
  const delta = newLiveEnd - liveEnd;
  const nextCursor = liveStart + prefix.length + clean.length;

  return {
    nextValue,
    nextCursor,
    nextSession: {
      ...session,
      sessionEnd: Math.max(newLiveEnd, session.sessionEnd + delta),
      liveStart,
      liveEnd: newLiveEnd,
      lastCursor: nextCursor,
    },
  };
}

export function commitLiveSegment(session: LiveDictationSession): LiveDictationSession {
  return {
    ...session,
    liveStart: session.lastCursor,
    liveEnd: session.lastCursor,
  };
}

export function revertDictationSession(
  currentValue: string,
  session: LiveDictationSession
): { nextValue: string; selStart: number; selEnd: number } {
  const start = Math.max(0, Math.min(session.sessionStart, currentValue.length));
  const end = Math.max(start, Math.min(session.sessionEnd, currentValue.length));
  const nextValue = currentValue.slice(0, start) + session.replacedText + currentValue.slice(end);
  return {
    nextValue,
    selStart: start,
    selEnd: start + session.replacedText.length,
  };
}

/** Keep tracked live ranges accurate if the user edits text manually while dictating. */
export function adjustSessionForUserEdit(
  prevValue: string,
  nextValue: string,
  session: LiveDictationSession
): LiveDictationSession {
  if (prevValue === nextValue) return session;
  const delta = nextValue.length - prevValue.length;

  let prefixLen = 0;
  const minLen = Math.min(prevValue.length, nextValue.length);
  while (prefixLen < minLen && prevValue.charCodeAt(prefixLen) === nextValue.charCodeAt(prefixLen)) {
    prefixLen += 1;
  }

  let suffixLen = 0;
  while (
    suffixLen < minLen - prefixLen &&
    prevValue.charCodeAt(prevValue.length - 1 - suffixLen) === nextValue.charCodeAt(nextValue.length - 1 - suffixLen)
  ) {
    suffixLen += 1;
  }

  const editStart = prefixLen;
  const prevEditEnd = prevValue.length - suffixLen;
  const clamp = (n: number) => Math.max(0, Math.min(n, nextValue.length));

  let { sessionStart, sessionEnd, liveStart, liveEnd, lastCursor } = session;

  if (prevEditEnd <= sessionStart) {
    // Edit occurred strictly before the dictation region.
    sessionStart = clamp(sessionStart + delta);
    sessionEnd = clamp(sessionEnd + delta);
    liveStart = clamp(liveStart + delta);
    liveEnd = clamp(liveEnd + delta);
    lastCursor = clamp(lastCursor + delta);
  } else if (editStart >= sessionEnd) {
    // Edit occurred strictly after the dictation region; tracked range unchanged.
  } else if (prevEditEnd <= liveStart) {
    // Edit occurred inside earlier committed segments before the active live segment.
    sessionEnd = clamp(sessionEnd + delta);
    liveStart = clamp(liveStart + delta);
    liveEnd = clamp(liveEnd + delta);
    lastCursor = clamp(lastCursor + delta);
  } else {
    // Edit overlapped the active live range.
    sessionEnd = clamp(sessionEnd + delta);
    liveEnd = clamp(Math.max(liveStart, liveEnd + delta));
    lastCursor = clamp(lastCursor + delta);
  }

  return {
    ...session,
    sessionStart,
    sessionEnd: Math.max(sessionStart, sessionEnd),
    liveStart: Math.max(sessionStart, Math.min(liveStart, sessionEnd)),
    liveEnd: Math.max(liveStart, Math.min(liveEnd, sessionEnd)),
    lastCursor: Math.max(sessionStart, Math.min(lastCursor, sessionEnd)),
  };
}

export type DictationPhase = "idle" | "recording" | "transcribing";

export interface DictationInputPresentation {
  isActive: boolean;
  isRecording: boolean;
  isTranscribing: boolean;
  placeholder: string;
  badgeLabel: string;
  compactBadgeLabel: string;
  hintLabel: string;
  ariaLabel: string;
}

/**
 * Pure presentation descriptor for inputs that accept live voice dictation.
 * Keeps placeholder, active status badge, and accessibility metadata consistent
 * across multi-line and single-line composers while keeping inputs editable.
 */
export function getDictationInputPresentation(
  phase: DictationPhase,
  idlePlaceholder: string
): DictationInputPresentation {
  if (phase === "recording") {
    return {
      isActive: true,
      isRecording: true,
      isTranscribing: false,
      placeholder: "Listening — speak to transcribe here (editable anytime)…",
      badgeLabel: "Transcribing live",
      compactBadgeLabel: "Transcribing",
      hintLabel: "Editable while speaking · Esc to revert",
      ariaLabel: "Voice transcription active",
    };
  }
  if (phase === "transcribing") {
    return {
      isActive: true,
      isRecording: false,
      isTranscribing: true,
      placeholder: "Finalizing voice transcript…",
      badgeLabel: "Finalizing transcript…",
      compactBadgeLabel: "Finalizing…",
      hintLabel: "Finishing last words",
      ariaLabel: "Finalizing voice transcription",
    };
  }
  return {
    isActive: false,
    isRecording: false,
    isTranscribing: false,
    placeholder: idlePlaceholder,
    badgeLabel: "",
    compactBadgeLabel: "",
    hintLabel: "",
    ariaLabel: "",
  };
}

export interface BrowserSpeechRecognitionEvent {
  resultIndex: number;
  results: {
    length: number;
    [index: number]: {
      isFinal: boolean;
      [altIndex: number]: { transcript: string };
    };
  };
}

export interface BrowserSpeechRecognition {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  onresult: ((ev: BrowserSpeechRecognitionEvent) => void) | null;
  onerror: ((ev: { error?: string }) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
  abort: () => void;
}

export type BrowserSpeechRecognitionCtor = new () => BrowserSpeechRecognition;

export function getBrowserSpeechRecognitionCtor(): BrowserSpeechRecognitionCtor | null {
  const w = window as unknown as {
    SpeechRecognition?: BrowserSpeechRecognitionCtor;
    webkitSpeechRecognition?: BrowserSpeechRecognitionCtor;
  };
  return w.SpeechRecognition || w.webkitSpeechRecognition || null;
}
