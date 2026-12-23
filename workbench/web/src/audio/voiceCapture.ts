/**
 * Low-latency browser audio helpers for local oMLX Parakeet v3 voice dictation.
 *
 * Encodes recorded audio directly to 16 kHz mono 16-bit PCM WAV in JS (~1-3 ms)
 * so the backend skips ffmpeg subprocesses and forwards raw WAV bytes straight to
 * oMLX for sub-300 ms end-to-end transcription.
 */

export const TARGET_SAMPLE_RATE = 16000;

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

/** Downmix and resample an AudioBuffer to 16 kHz mono 16-bit PCM WAV. */
export function encodeMono16kWav(buffer: AudioBuffer): Blob {
  const numChannels = Math.max(1, buffer.numberOfChannels);
  const srcRate = buffer.sampleRate;
  const srcLen = buffer.length;

  // Mix down to mono Float32Array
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

  // Fast box/linear resample to 16 kHz
  const dstRate = TARGET_SAMPLE_RATE;
  let samples: Float32Array;
  if (srcRate === dstRate) {
    samples = mono;
  } else {
    const ratio = srcRate / dstRate;
    const dstLen = Math.max(1, Math.round(srcLen / ratio));
    samples = new Float32Array(dstLen);
    if (ratio > 1) {
      // Downsampling: average each window to avoid aliasing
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
      // Upsampling: linear interpolation
      for (let i = 0; i < dstLen; i += 1) {
        const pos = i * ratio;
        const idx = Math.floor(pos);
        const frac = pos - idx;
        const a = mono[Math.min(idx, srcLen - 1)];
        const b = mono[Math.min(idx + 1, srcLen - 1)];
        samples[i] = a + (b - a) * frac;
      }
    }
  }

  const dataByteLen = samples.length * 2;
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
  for (let i = 0; i < samples.length; i += 1) {
    const clamped = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(offset, clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff, true);
    offset += 2;
  }

  return new Blob([arrayBuffer], { type: "audio/wav" });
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
