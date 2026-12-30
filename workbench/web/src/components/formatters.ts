/**
 * Safe numeric and tool-metadata formatters resilient to null, undefined, and
 * non-finite values arriving from in-progress live SSE updates or partial rows.
 */

export function isFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

/**
 * Format a single tool step duration (e.g. `1.3s`), or return `null` when the
 * tool is still running or no valid non-negative duration was reported.
 */
export function formatToolDuration(seconds?: number | null): string | null {
  if (!isFiniteNumber(seconds) || seconds < 0) return null;
  return `${seconds.toFixed(1)}s`;
}

/**
 * Format a USD amount to two decimal places (e.g. `$0.42`), returning `null`
 * when missing, invalid, negative, or (when `hideZero` is set) zero.
 */
export function formatUsd(
  amount?: number | null,
  opts?: { hideZero?: boolean }
): string | null {
  if (!isFiniteNumber(amount) || amount < 0) return null;
  if (opts?.hideZero && amount <= 0) return null;
  return `$${amount.toFixed(2)}`;
}

/**
 * Format an elapsed duration in whole seconds/minutes/hours (`0s`, `2m 15s`, `1h 4m`).
 */
export function formatDuration(seconds?: number | null): string {
  if (!isFiniteNumber(seconds) || seconds <= 0) return "0s";
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const remS = s % 60;
  if (m < 60) return remS > 0 ? `${m}m ${remS}s` : `${m}m`;
  const h = Math.floor(m / 60);
  const remM = m % 60;
  return remM > 0 ? `${h}h ${remM}m` : `${h}h`;
}

/**
 * Format a task duration badge, or return `null` when missing or zero.
 */
export function formatTaskDuration(seconds?: number | null): string | null {
  if (!isFiniteNumber(seconds) || seconds <= 0) return null;
  return formatDuration(seconds);
}

/**
 * Format a token count compactly (`0`, `850`, `12.4k`, `1.2M`).
 */
export function formatTokens(n?: number | null): string {
  if (!isFiniteNumber(n) || n <= 0) return "0";
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}k`;
  return String(Math.round(n));
}

/**
 * Safely summarize a tool call's parameters into a short single-line preview.
 */
export function summarizeToolParameters(
  parameters?: Record<string, unknown> | null
): string {
  const params =
    parameters && typeof parameters === "object" && !Array.isArray(parameters)
      ? parameters
      : {};
  const direct =
    (typeof params.CommandLine === "string" && params.CommandLine) ||
    (typeof params.command === "string" && params.command) ||
    (typeof params.Path === "string" && params.Path) ||
    (typeof params.file_path === "string" && params.file_path);
  if (direct) return direct;
  try {
    return JSON.stringify(params).slice(0, 90);
  } catch {
    return "{}";
  }
}
