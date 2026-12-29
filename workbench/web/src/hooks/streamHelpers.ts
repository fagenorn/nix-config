export const PURGE_ON_TASK_STATUSES = new Set([
  "queued",
  "ready",
  "shipped",
  "failed",
  "stopped",
  "cancelled",
]);

/**
 * Extract the updated task status from a `task.updated` SSE event payload.
 * Backend emits `{"task": task}` so status normally lives at `payload.task.status`,
 * with a fallback to top-level `payload.status`.
 */
export function extractTaskUpdatedStatus(
  payload: Record<string, unknown> | undefined | null
): string {
  if (!payload) return "";
  const taskObj = payload.task as { status?: string } | undefined;
  return String(taskObj?.status || payload.status || "");
}

/**
 * Determine whether `EventSource.onopen` should trigger a bootstrap refresh.
 * Always refresh on reconnects (`hasOpenedOnce`) OR if initial `api.bootstrap()`
 * has not succeeded yet (`!hasData`).
 */
export function shouldRefreshOnStreamOpen(hasOpenedOnce: boolean, hasData: boolean): boolean {
  return hasOpenedOnce || !hasData;
}
