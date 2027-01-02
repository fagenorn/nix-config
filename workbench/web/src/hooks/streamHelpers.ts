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

export interface SettingsVersionCursor {
  version: number;
  epoch: string;
}

export interface SettingsVersionMeta {
  version?: number | null;
  epoch?: string | null;
}

function hasValidVersion(v: number | null | undefined): v is number {
  return typeof v === "number" && Number.isFinite(v);
}

/**
 * Evaluate whether an incoming settings payload (from POST /api/settings response
 * or `settings.updated` SSE event) is newer than (or from a new server epoch after)
 * the last applied settings snapshot.
 */
export function evaluateSettingsUpdate(
  cursor: SettingsVersionCursor,
  incoming?: SettingsVersionMeta | null
): { apply: boolean; nextCursor: SettingsVersionCursor } {
  const incEpoch = String(incoming?.epoch || "").trim();
  const incVersion = hasValidVersion(incoming?.version) ? incoming.version : null;

  // A new non-empty server epoch indicates a server restart: reset cursor cleanly.
  if (incEpoch && cursor.epoch && incEpoch !== cursor.epoch) {
    return {
      apply: true,
      nextCursor: {
        epoch: incEpoch,
        version: incVersion ?? -1,
      },
    };
  }

  const nextEpoch = incEpoch || cursor.epoch;
  if (incVersion === null) {
    return {
      apply: true,
      nextCursor: { epoch: nextEpoch, version: cursor.version },
    };
  }

  if (incVersion < cursor.version) {
    return { apply: false, nextCursor: cursor };
  }

  return {
    apply: true,
    nextCursor: { epoch: nextEpoch, version: incVersion },
  };
}

/**
 * Reconcile settings from a completed `/api/bootstrap` response against the
 * current client state so an older in-flight bootstrap never clobbers a newer
 * saved or SSE-delivered settings update.
 */
export function reconcileBootstrapSettings<T>(
  prevSettings: T | null,
  bootSettings: T,
  opts: {
    cursor: SettingsVersionCursor;
    bootMeta?: SettingsVersionMeta | null;
    startedMutationSeq: number;
    currentMutationSeq: number;
  }
): { settings: T; nextCursor: SettingsVersionCursor; preservedPrevious: boolean } {
  const incEpoch = String(opts.bootMeta?.epoch || "").trim();
  const incVersion = hasValidVersion(opts.bootMeta?.version) ? opts.bootMeta.version : null;
  const epochChanged = Boolean(incEpoch && opts.cursor.epoch && incEpoch !== opts.cursor.epoch);

  if (prevSettings === null || epochChanged) {
    return {
      settings: bootSettings,
      nextCursor: {
        epoch: incEpoch || opts.cursor.epoch,
        version: incVersion ?? (epochChanged ? -1 : opts.cursor.version),
      },
      preservedPrevious: false,
    };
  }

  const nextEpoch = incEpoch || opts.cursor.epoch;

  // Reject a bootstrap response whose version is strictly older than our current settings.
  if (incVersion !== null && incVersion < opts.cursor.version) {
    return {
      settings: prevSettings,
      nextCursor: opts.cursor,
      preservedPrevious: true,
    };
  }

  // If a direct settings save or SSE settings.updated arrived while this bootstrap was in flight,
  // only accept bootSettings when it carries a strictly newer server version.
  if (opts.currentMutationSeq !== opts.startedMutationSeq) {
    if (incVersion !== null && incVersion > opts.cursor.version) {
      return {
        settings: bootSettings,
        nextCursor: { epoch: nextEpoch, version: incVersion },
        preservedPrevious: false,
      };
    }
    return {
      settings: prevSettings,
      nextCursor: opts.cursor,
      preservedPrevious: true,
    };
  }

  return {
    settings: bootSettings,
    nextCursor: {
      epoch: nextEpoch,
      version: incVersion !== null ? Math.max(opts.cursor.version, incVersion) : opts.cursor.version,
    },
    preservedPrevious: false,
  };
}
