/**
 * Low-latency browser audio helpers for local oMLX Parakeet v3 live voice dictation.
 *
 * Continuously captures 16 kHz mono PCM samples in memory so live snapshots can be
 * encoded into raw 16-bit PCM WAV in <1 ms (zero ffmpeg overhead) and streamed
 * incrementally into the composer while the user speaks.
 */

export const TARGET_SAMPLE_RATE = 16000;
export const DEFAULT_SPEECH_RMS_THRESHOLD = 0.008;
export const DEFAULT_MIN_SPEECH_RMS = 0.006;
export const DEFAULT_MAX_SPEECH_RMS = 0.045;
export const DEFAULT_NOISE_FLOOR_MULTIPLIER = 2.6;
export const DEFAULT_PRE_ROLL_MS = 450;
export const DEFAULT_SPEECH_HANGOVER_MS = 220;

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

export function computeRms(samples: Float32Array): number {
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
  minSpeechRms?: number;
  maxSpeechRms?: number;
  adaptiveVad?: boolean;
  preRollMs?: number;
  speechHangoverMs?: number;
}

export interface ConsumeSamplesOptions {
  overlapSamples?: number;
}

/**
 * Pure 16 kHz mono PCM segment accumulator with adaptive noise-floor VAD,
 * rolling pre-roll, low-energy pause-seeking split discovery, and overlap-safe
 * sample consumption. Separated from Web Audio APIs so it can be thoroughly
 * tested in Node with deterministic synthetic audio.
 */
export class PcmSegmentBuffer {
  private chunks: Float32Array[] = [];
  private totalSamples = 0;
  private lastSnapshotSamples = 0;
  private retainedOverlapSamples = 0;
  private segmentHasSpeech = false;
  private speechSinceSnapshot = false;
  private lastSpeechAtMs = 0;
  private noiseFloorRms = 0;
  private noiseSamplesSeen = 0;

  private readonly baseThreshold: number;
  private readonly minSpeechRms: number;
  private readonly maxSpeechRms: number;
  private readonly adaptiveVad: boolean;
  private readonly preRollSamples: number;
  private readonly speechHangoverMs: number;

  constructor(opts: LivePcmCaptureOptions = {}) {
    this.baseThreshold = opts.speechRmsThreshold ?? DEFAULT_SPEECH_RMS_THRESHOLD;
    this.minSpeechRms = opts.minSpeechRms ?? Math.min(this.baseThreshold, DEFAULT_MIN_SPEECH_RMS);
    this.maxSpeechRms = opts.maxSpeechRms ?? Math.max(this.baseThreshold, DEFAULT_MAX_SPEECH_RMS);
    this.adaptiveVad = opts.adaptiveVad ?? opts.speechRmsThreshold === undefined;
    this.preRollSamples = Math.round(((opts.preRollMs ?? DEFAULT_PRE_ROLL_MS) / 1000) * TARGET_SAMPLE_RATE);
    this.speechHangoverMs = opts.speechHangoverMs ?? DEFAULT_SPEECH_HANGOVER_MS;
  }

  getEffectiveThreshold(): number {
    if (!this.adaptiveVad || this.noiseSamplesSeen === 0) {
      return this.baseThreshold;
    }
    const adaptive = this.noiseFloorRms * DEFAULT_NOISE_FLOOR_MULTIPLIER;
    return Math.max(this.minSpeechRms, Math.min(this.maxSpeechRms, Math.max(this.baseThreshold, adaptive)));
  }

  push(resampled16k: Float32Array, nowMs = performance.now()): void {
    if (resampled16k.length === 0) return;

    const rms = computeRms(resampled16k);
    this.chunks.push(resampled16k);
    this.totalSamples += resampled16k.length;

    // On the very first adaptive frame, calibrate the noise floor from steady low-level
    // room ambience (<= 0.025 RMS) before evaluating speech so a constant fan/AC hum
    // never falsely locks the buffer into permanent speech.
    if (this.adaptiveVad && this.noiseSamplesSeen === 0) {
      this.noiseFloorRms = rms <= 0.025 ? rms : Math.min(this.baseThreshold * 0.5, rms * 0.25);
      this.noiseSamplesSeen = 1;
    }

    const threshold = this.getEffectiveThreshold();
    const isSpeechFrame = rms >= threshold;
    if (isSpeechFrame) {
      this.segmentHasSpeech = true;
      this.speechSinceSnapshot = true;
      this.lastSpeechAtMs = nowMs;
      // If steady low-level ambient noise rises slightly above an old floor (e.g. a fan turning on
      // mid-dictation), let the noise floor slowly adapt upward so pause detection recovers.
      if (this.adaptiveVad && rms <= 0.025 && rms < threshold * 1.8) {
        this.noiseFloorRms = this.noiseFloorRms * 0.95 + rms * 0.05;
        this.noiseSamplesSeen += 1;
      }
    } else {
      if (this.adaptiveVad) {
        // Track ambient noise floor from quiet frames so fan/AC hum doesn't block pause commits.
        const alpha = rms < this.noiseFloorRms ? 0.1 : 0.05;
        this.noiseFloorRms = this.noiseFloorRms * (1 - alpha) + rms * alpha;
        this.noiseSamplesSeen += 1;
      }

      const inHangover =
        this.segmentHasSpeech &&
        this.lastSpeechAtMs > 0 &&
        nowMs - this.lastSpeechAtMs <= this.speechHangoverMs;
      if (inHangover) {
        // Keep trailing soft consonants attached to active speech without extending silence indefinitely.
        this.speechSinceSnapshot = true;
      } else if (!this.segmentHasSpeech && this.totalSamples > this.preRollSamples) {
        this.trimLeadingSamples(this.totalSamples - this.preRollSamples);
      }
    }
  }

  private trimLeadingSamples(toDrop: number): void {
    const drop = Math.max(0, Math.min(toDrop, this.totalSamples));
    let remaining = drop;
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
    this.lastSnapshotSamples = Math.max(0, this.lastSnapshotSamples - drop);
    this.retainedOverlapSamples = Math.max(0, this.retainedOverlapSamples - drop);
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

  getSilenceDurationMs(nowMs = performance.now()): number {
    if (!this.segmentHasSpeech || this.lastSpeechAtMs <= 0) return 0;
    return Math.max(0, nowMs - this.lastSpeechAtMs);
  }

  /**
   * Copy samples in [0, sampleCount) into a contiguous Float32Array for energy analysis.
   */
  private sliceFlat(startSample: number, endSample: number): Float32Array {
    const start = Math.max(0, Math.min(startSample, this.totalSamples));
    const end = Math.max(start, Math.min(endSample, this.totalSamples));
    const out = new Float32Array(end - start);
    if (out.length === 0) return out;

    let pos = 0;
    let outIdx = 0;
    for (let i = 0; i < this.chunks.length && outIdx < out.length; i += 1) {
      const chunk = this.chunks[i];
      const chunkEnd = pos + chunk.length;
      if (chunkEnd > start && pos < end) {
        const s = Math.max(0, start - pos);
        const e = Math.min(chunk.length, end - pos);
        out.set(chunk.subarray(s, e), outIdx);
        outIdx += e - s;
      }
      pos = chunkEnd;
    }
    return out;
  }

  /**
   * Find the sample index at the center of the lowest-energy trough inside
   * [minSample, maxSample], allowing forced long-segment commits to split
   * between words/breaths instead of blindly chopping mid-word.
   */
  findLowEnergySplitSample(minSample: number, maxSample: number, windowMs = 160): number {
    const lo = Math.max(0, Math.min(Math.floor(minSample), this.totalSamples));
    const hi = Math.max(lo, Math.min(Math.floor(maxSample), this.totalSamples));
    if (hi <= lo) return hi;

    const windowSamples = Math.max(160, Math.round((windowMs / 1000) * TARGET_SAMPLE_RATE));
    const hopSamples = Math.max(80, Math.round(0.02 * TARGET_SAMPLE_RATE)); // 20 ms hop
    const slice = this.sliceFlat(lo, hi);
    if (slice.length <= windowSamples) {
      return hi;
    }

    // Prefix sum of squares for O(n) exact windowed RMS search.
    const prefixSq = new Float64Array(slice.length + 1);
    for (let i = 0; i < slice.length; i += 1) {
      const v = slice[i];
      prefixSq[i + 1] = prefixSq[i] + v * v;
    }

    let bestCenter = hi;
    let bestEnergy = Number.POSITIVE_INFINITY;
    for (let start = 0; start + windowSamples <= slice.length; start += hopSamples) {
      const energy = (prefixSq[start + windowSamples] - prefixSq[start]) / windowSamples;
      if (energy <= bestEnergy) {
        bestEnergy = energy;
        bestCenter = lo + start + Math.floor(windowSamples / 2);
      }
    }
    return Math.max(lo, Math.min(hi, bestCenter));
  }

  /** Snapshot [0, sampleCount) (default: entire active segment) into a 16 kHz mono WAV Blob. */
  snapshotWav(sampleCount?: number): { blob: Blob; sampleCount: number } | null {
    if (this.totalSamples <= 0) return null;
    const count =
      sampleCount === undefined
        ? this.totalSamples
        : Math.max(0, Math.min(Math.floor(sampleCount), this.totalSamples));
    if (count <= 0) return null;

    const blob = encodePcmChunksToWav(this.chunks, count);
    this.lastSnapshotSamples = Math.max(this.lastSnapshotSamples, count);
    if (count >= this.totalSamples) {
      this.speechSinceSnapshot = false;
    } else {
      // Tail samples after `count` have not been snapshotted yet.
      this.speechSinceSnapshot = this.hasSpeechInRange(count, this.totalSamples);
    }
    return { blob, sampleCount: count };
  }

  private hasSpeechInRange(startSample: number, endSample: number): boolean {
    if (endSample <= startSample) return false;
    const threshold = this.getEffectiveThreshold();
    const frameSize = Math.round(0.06 * TARGET_SAMPLE_RATE); // 60 ms analysis frame
    const slice = this.sliceFlat(startSample, endSample);
    for (let i = 0; i < slice.length; i += frameSize) {
      const sub = slice.subarray(i, Math.min(slice.length, i + frameSize));
      if (computeRms(sub) >= threshold) {
        return true;
      }
    }
    return false;
  }

  /**
   * Drop the first `sampleCount` samples after a segment commit while optionally
   * retaining a short audio overlap (`overlapSamples`) so forced mid-speech splits
   * never slice a word in half, and preserving any new speech captured during the
   * in-flight HTTP request.
   */
  consumeSamples(sampleCount: number, opts: ConsumeSamplesOptions = {}, nowMs = performance.now()): void {
    const clampedCount = Math.max(0, Math.min(Math.floor(sampleCount), this.totalSamples));
    const overlap = Math.max(0, Math.min(Math.floor(opts.overlapSamples ?? 0), clampedCount));
    const drop = Math.max(0, clampedCount - overlap);
    if (drop > 0) {
      this.trimLeadingSamples(drop);
    }
    this.retainedOverlapSamples = Math.min(overlap, this.totalSamples);
    this.lastSnapshotSamples = 0;

    // Check whether new samples *beyond* the retained overlap contain speech so
    // an overlap commit followed by silence does not trigger spurious re-transcriptions.
    const freshHasSpeech = this.hasSpeechInRange(this.retainedOverlapSamples, this.totalSamples);
    const anyHasSpeech = freshHasSpeech || this.hasSpeechInRange(0, this.totalSamples);

    this.segmentHasSpeech = freshHasSpeech || (this.retainedOverlapSamples > 0 && anyHasSpeech && this.totalSamples > this.retainedOverlapSamples);
    this.speechSinceSnapshot = freshHasSpeech;
    this.lastSpeechAtMs = freshHasSpeech ? nowMs : 0;
  }

  resetSegment(): void {
    this.chunks = [];
    this.totalSamples = 0;
    this.lastSnapshotSamples = 0;
    this.retainedOverlapSamples = 0;
    this.segmentHasSpeech = false;
    this.speechSinceSnapshot = false;
    this.lastSpeechAtMs = 0;
  }
}

/**
 * Continuous 16 kHz mono PCM microphone capture with rolling pre-roll,
 * adaptive voice activity tracking, low-energy pause-seeking splits,
 * overlap-safe segment trimming, and shared AnalyserNode for level metering.
 */
export class LivePcmCapture {
  private ctx: AudioContext | null = null;
  private source: MediaStreamAudioSourceNode | null = null;
  private analyser: AnalyserNode | null = null;
  private processor: ScriptProcessorNode | null = null;
  private silentGain: GainNode | null = null;

  private readonly buffer: PcmSegmentBuffer;
  private stopped = false;

  constructor(stream: MediaStream, opts: LivePcmCaptureOptions = {}) {
    const Ctor = getAudioContextCtor();
    if (!Ctor) {
      throw new Error("Web Audio API is not available in this browser");
    }
    this.buffer = new PcmSegmentBuffer(opts);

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
      this.buffer.push(resampled, performance.now());
    };

    source.connect(analyser);
    source.connect(processor);
    processor.connect(silentGain);
    silentGain.connect(ctx.destination);

    if (ctx.state === "suspended") {
      ctx.resume().catch(() => {});
    }
  }

  getAnalyser(): AnalyserNode | null {
    return this.analyser;
  }

  getSegmentSampleCount(): number {
    return this.buffer.getSegmentSampleCount();
  }

  getSegmentDurationMs(): number {
    return this.buffer.getSegmentDurationMs();
  }

  hasSpeech(): boolean {
    return this.buffer.hasSpeech();
  }

  hasNewSpeechSinceSnapshot(): boolean {
    return this.buffer.hasNewSpeechSinceSnapshot();
  }

  getSamplesSinceLastSnapshot(): number {
    return this.buffer.getSamplesSinceLastSnapshot();
  }

  getSilenceDurationMs(now = performance.now()): number {
    return this.buffer.getSilenceDurationMs(now);
  }

  findLowEnergySplitSample(minSample: number, maxSample: number, windowMs = 160): number {
    return this.buffer.findLowEnergySplitSample(minSample, maxSample, windowMs);
  }

  snapshotWav(sampleCount?: number): { blob: Blob; sampleCount: number } | null {
    return this.buffer.snapshotWav(sampleCount);
  }

  consumeSamples(sampleCount: number, opts?: ConsumeSamplesOptions): void {
    this.buffer.consumeSamples(sampleCount, opts, performance.now());
  }

  resetSegment(): void {
    this.buffer.resetSegment();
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

interface WordToken {
  raw: string;
  norm: string;
  start: number;
  end: number;
}

function tokenizeWords(text: string): WordToken[] {
  const tokens: WordToken[] = [];
  const re = /\S+/g;
  let m: RegExpExecArray | null;
  while ((m = re.exec(text)) !== null) {
    const raw = m[0];
    const norm = raw.toLowerCase().replace(/^[^a-z0-9']+|[^a-z0-9']+$/g, "");
    tokens.push({ raw, norm, start: m.index, end: m.index + raw.length });
  }
  return tokens;
}

function joinWithSmartSpace(left: string, right: string): string {
  const a = left.trim();
  const b = right.trim();
  if (!a) return b;
  if (!b) return a;
  if (/^[,.;:!?)\]}]/.test(b)) return `${a}${b}`;
  return `${a} ${b}`;
}

/**
 * Deduplicate overlapping boundary words when a long continuous-speech segment
 * was split with brief audio overlap (~700ms). Strips only the matched prefix of
 * `nextSegmentText` that already appears at the tail of `committedTail`.
 */
export function dedupeSegmentOverlap(committedTail: string, nextSegmentText: string): string {
  const prevClean = committedTail.trim();
  const nextClean = nextSegmentText.trim();
  if (!prevClean || !nextClean) return nextClean;

  const prevTokens = tokenizeWords(prevClean).filter((t) => t.norm.length > 0);
  const nextTokens = tokenizeWords(nextClean);
  const nextNonEmpty = nextTokens.filter((t) => t.norm.length > 0);
  if (prevTokens.length === 0 || nextNonEmpty.length === 0) return nextClean;

  const maxOverlap = Math.min(12, prevTokens.length, nextNonEmpty.length);
  for (let k = maxOverlap; k >= 1; k -= 1) {
    let match = true;
    for (let i = 0; i < k; i += 1) {
      if (prevTokens[prevTokens.length - k + i].norm !== nextNonEmpty[i].norm) {
        match = false;
        break;
      }
    }
    if (!match) continue;
    // Require either >= 2 matching words or a single distinctive (>= 4 char) word
    // to avoid accidentally stripping common filler/articles ("a", "I", "to", "the").
    if (k === 1 && nextNonEmpty[0].norm.length < 4) {
      continue;
    }
    if (k >= nextNonEmpty.length) {
      return "";
    }
    const cutStart = nextNonEmpty[k].start;
    return nextClean.slice(cutStart).trim();
  }

  return nextClean;
}

/**
 * Reconcile a new snapshot or final transcription against the already-previewed
 * text for the same active segment.
 *
 * Allows normal incremental growth and minor word/punctuation refinements, while
 * preventing truncated/partial responses (especially on Stop) from erasing earlier
 * words the user already saw during live preview.
 */
export function reconcileSegmentTranscript(
  prevText: string,
  nextText: string,
  opts: { isFinal?: boolean } = {}
): string {
  const prevClean = prevText.trim();
  const nextClean = nextText.trim();
  if (!nextClean) return prevClean;
  if (!prevClean) return nextClean;

  const prevTokens = tokenizeWords(prevClean);
  const nextTokens = tokenizeWords(nextClean);
  const prevNorms = prevTokens.map((t) => t.norm).filter(Boolean);
  const nextNorms = nextTokens.map((t) => t.norm).filter(Boolean);

  if (prevNorms.length < 4 || nextNorms.length === 0) {
    return nextClean;
  }

  // Case 1: `next` dropped a leading prefix of `prev` and starts somewhere inside/at the tail of `prev`.
  // Example: prev = "could you review the transcription system because I feel like it drops words"
  //          next = "because I feel like it drops words at the end"
  // Look for a contiguous >= 2-word anchor at the start of `next` appearing at index >= 2 in `prev`.
  if (nextNorms.length >= 2) {
    const anchorLen = Math.min(3, nextNorms.length);
    const nextStartPos = nextTokens.findIndex((t) => t.norm.length > 0);
    const prevNonEmpty = prevTokens.filter((t) => t.norm.length > 0);

    // First verify `next` does NOT already start near the beginning of `prev`.
    let startsAtBeginning = false;
    for (let p = 0; p <= Math.min(1, prevNonEmpty.length - 1); p += 1) {
      if (prevNonEmpty[p].norm === nextNorms[0]) {
        startsAtBeginning = true;
        break;
      }
    }

    if (!startsAtBeginning && nextStartPos >= 0) {
      for (let p = 2; p <= prevNonEmpty.length - anchorLen; p += 1) {
        let matched = true;
        for (let j = 0; j < anchorLen; j += 1) {
          if (prevNonEmpty[p + j].norm !== nextNorms[j]) {
            matched = false;
            break;
          }
        }
        if (matched) {
          const preservedPrefix = prevClean.slice(0, prevNonEmpty[p].start).trim();
          return joinWithSmartSpace(preservedPrefix, nextClean);
        }
      }
    }
  }

  // Case 2: Severe unexpected shrinkage (>40% of words lost on a substantial preview).
  // During Stop finalization or a transient decode glitch, never let a much shorter
  // transcript silently wipe out a long already-visible preview.
  const shrinkThreshold = opts.isFinal ? 0.65 : 0.55;
  if (prevNorms.length >= 6 && nextNorms.length < Math.ceil(prevNorms.length * shrinkThreshold)) {
    // Check if `next` is a continuation/tail appended after the end of `prev`.
    const deduped = dedupeSegmentOverlap(prevClean, nextClean);
    if (!deduped) {
      // `next` was already a suffix of `prev` — keep full `prev`.
      return prevClean;
    }
    if (deduped !== nextClean) {
      // `next` overlapped the tail of `prev` and added new words — append only the new words.
      return joinWithSmartSpace(prevClean, deduped);
    }

    // Check if `next` starts with the beginning of `prev` (meaning the tail was truncated!).
    const startsWithPrevHead =
      prevNorms[0] === nextNorms[0] &&
      (nextNorms.length === 1 || prevNorms[1] === nextNorms[1]);
    if (startsWithPrevHead) {
      return prevClean;
    }

    // Otherwise on Stop finalization, preserve the longer preview instead of dropping half the sentence.
    if (opts.isFinal) {
      return prevClean;
    }
  }

  return nextClean;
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
  isLocked: boolean;
  placeholder: string;
  ariaLabel: string;
}

/**
 * Pure presentation descriptor for inputs during live voice dictation.
 * Locks inputs as read-only while recording or finalizing transcription,
 * then restores normal editing once dictation returns to idle.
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
      isLocked: true,
      placeholder: "Listening…",
      ariaLabel: "Voice transcription active",
    };
  }
  if (phase === "transcribing") {
    return {
      isActive: true,
      isRecording: false,
      isTranscribing: true,
      isLocked: true,
      placeholder: "Finalizing transcript…",
      ariaLabel: "Finalizing voice transcription",
    };
  }
  return {
    isActive: false,
    isRecording: false,
    isTranscribing: false,
    isLocked: false,
    placeholder: idlePlaceholder,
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

export interface BrowserSpeechTracker {
  /** Next result index in `ev.results` that has NOT yet been committed. */
  committedUpTo: number;
  /** Latest preview text for the currently uncommitted range `[committedUpTo .. end)`. */
  uncommittedPreview: string;
}

export function createBrowserSpeechTracker(): BrowserSpeechTracker {
  return { committedUpTo: 0, uncommittedPreview: "" };
}

/**
 * Process a Web Speech API `onresult` event without losing earlier interim
 * text when browsers jump `resultIndex` or emit partial finalization on Stop.
 *
 * Returns any newly finalized contiguous segments to commit (in order) plus the
 * remaining live interim text for the active segment.
 */
export function processBrowserSpeechResult(
  tracker: BrowserSpeechTracker,
  ev: BrowserSpeechRecognitionEvent,
  opts: { isStopping?: boolean } = {}
): {
  nextTracker: BrowserSpeechTracker;
  commitSegments: string[];
  liveInterim: string;
} {
  const results = ev.results;
  const total = results?.length ?? 0;

  // If the browser reset its internal results list (shorter than our cursor), reset cursor safely.
  let cursor = tracker.committedUpTo <= total ? tracker.committedUpTo : 0;
  let prevPreview = tracker.uncommittedPreview;
  const commitSegments: string[] = [];

  // Advance contiguously through finalized results starting at `cursor`.
  // Never skip over an unfinalized earlier index — that is what caused earlier
  // preview text to vanish when a later index finalized on Stop.
  const newlyFinalParts: string[] = [];
  while (cursor < total && results[cursor]?.isFinal) {
    const piece = (results[cursor]?.[0]?.transcript || "").trim();
    if (piece) newlyFinalParts.push(piece);
    cursor += 1;
  }

  // Collect all remaining uncommitted results (both interim and any out-of-order finals).
  const remainingParts: string[] = [];
  for (let i = cursor; i < total; i += 1) {
    const piece = (results[i]?.[0]?.transcript || "").trim();
    if (piece) remainingParts.push(piece);
  }
  const remainingText = remainingParts.join(" ").trim();

  if (newlyFinalParts.length > 0) {
    const finalizedText = newlyFinalParts.join(" ").trim();
    if (!remainingText) {
      // Everything uncommitted finalized at once — reconcile against prior preview
      // so a truncated final emission on Stop cannot wipe earlier previewed words.
      const safeFinal = reconcileSegmentTranscript(prevPreview, finalizedText, {
        isFinal: opts.isStopping ?? true,
      });
      if (safeFinal) commitSegments.push(safeFinal);
      prevPreview = "";
    } else {
      // Only a prefix finalized while newer interim speech continues after it.
      commitSegments.push(finalizedText);
      prevPreview = remainingText;
    }
  } else if (remainingText) {
    prevPreview = reconcileSegmentTranscript(prevPreview, remainingText, {
      isFinal: opts.isStopping,
    });
  }

  return {
    nextTracker: {
      committedUpTo: cursor,
      uncommittedPreview: prevPreview,
    },
    commitSegments,
    liveInterim: remainingText ? prevPreview : "",
  };
}
