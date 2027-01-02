import type { BackendStatus, Settings } from "../types";

export interface GlobalDefaultsDraft {
  default_backend: string;
  default_model: string;
  default_effort: string;
  max_parallel_tasks: number;
  auto_clarify: boolean;
  auto_decompose: boolean;
}

export const PARALLEL_AGENT_PRESETS = [2, 4, 6, 8, 12, 16] as const;

export const EFFORT_OPTIONS: ReadonlyArray<{ value: string; label: string }> = [
  { value: "low", label: "Low (fastest)" },
  { value: "medium", label: "Medium" },
  { value: "high", label: "High (recommended)" },
  { value: "xhigh", label: "Extra High" },
];

export function extractGlobalDefaults(
  settings: Partial<Settings> | null | undefined
): GlobalDefaultsDraft {
  const rawMax = Number(settings?.max_parallel_tasks);
  const maxParallel =
    Number.isFinite(rawMax) && rawMax >= 1 ? Math.min(16, Math.round(rawMax)) : 6;
  return {
    default_backend: String(settings?.default_backend || "agy"),
    default_model: String(settings?.default_model ?? ""),
    default_effort: String(settings?.default_effort || "high"),
    max_parallel_tasks: maxParallel,
    auto_clarify: Boolean(settings?.auto_clarify ?? true),
    auto_decompose: Boolean(settings?.auto_decompose ?? true),
  };
}

export function areGlobalDefaultsEqual(
  a: GlobalDefaultsDraft,
  b: GlobalDefaultsDraft
): boolean {
  return (
    a.default_backend === b.default_backend &&
    a.default_model === b.default_model &&
    a.default_effort === b.default_effort &&
    a.max_parallel_tasks === b.max_parallel_tasks &&
    a.auto_clarify === b.auto_clarify &&
    a.auto_decompose === b.auto_decompose
  );
}

/**
 * Reconcile an authoritative server settings snapshot (`incoming`) against the
 * current form values (`draft`) and the last synced server snapshot (`baseline`).
 *
 * - Unchanged server snapshots (`incoming == baseline`) leave `draft` untouched so
 *   unrelated SSE refreshes never erase in-progress user edits.
 * - Changed server snapshots update every field the user has not locally modified
 *   while preserving local unsaved edits (keeping backend + model paired when the
 *   user changed backend locally).
 */
export function reconcileGlobalDefaults(
  draft: GlobalDefaultsDraft,
  baseline: GlobalDefaultsDraft,
  incoming: GlobalDefaultsDraft
): { draft: GlobalDefaultsDraft; baseline: GlobalDefaultsDraft } {
  if (areGlobalDefaultsEqual(incoming, baseline)) {
    return { draft, baseline };
  }

  const backendOrModelDirty =
    draft.default_backend !== baseline.default_backend ||
    draft.default_model !== baseline.default_model;

  return {
    draft: {
      default_backend: backendOrModelDirty ? draft.default_backend : incoming.default_backend,
      default_model: backendOrModelDirty ? draft.default_model : incoming.default_model,
      default_effort:
        draft.default_effort !== baseline.default_effort
          ? draft.default_effort
          : incoming.default_effort,
      max_parallel_tasks:
        draft.max_parallel_tasks !== baseline.max_parallel_tasks
          ? draft.max_parallel_tasks
          : incoming.max_parallel_tasks,
      auto_clarify:
        draft.auto_clarify !== baseline.auto_clarify
          ? draft.auto_clarify
          : incoming.auto_clarify,
      auto_decompose:
        draft.auto_decompose !== baseline.auto_decompose
          ? draft.auto_decompose
          : incoming.auto_decompose,
    },
    baseline: incoming,
  };
}

export function getBackendOptions(
  backends: BackendStatus[],
  currentBackend: string
): { id: string; label: string }[] {
  const opts = backends.map((b) => ({ id: b.id, label: b.label }));
  if (currentBackend && !opts.some((b) => b.id === currentBackend)) {
    opts.unshift({ id: currentBackend, label: `${currentBackend} (saved)` });
  }
  return opts;
}

export function getModelOptionsForBackend(
  backends: BackendStatus[],
  backendId: string,
  currentModel: string
): { id: string; label: string }[] {
  const active = backends.find((b) => b.id === backendId);
  const models = active?.models ? [...active.models] : [];
  if (currentModel && !models.some((m) => m.id === currentModel)) {
    models.unshift({ id: currentModel, label: `${currentModel} (saved)` });
  }
  return models;
}

export function getEffortOptions(currentEffort: string): { value: string; label: string }[] {
  const opts = EFFORT_OPTIONS.map((o) => ({ value: o.value, label: o.label }));
  if (currentEffort && !opts.some((o) => o.value === currentEffort)) {
    opts.push({ value: currentEffort, label: `${currentEffort} (saved)` });
  }
  return opts;
}

export function getParallelAgentOptions(currentValue: number): number[] {
  const base: number[] = [...PARALLEL_AGENT_PRESETS];
  if (Number.isFinite(currentValue) && currentValue >= 1 && !base.includes(currentValue)) {
    base.push(Math.round(currentValue));
    base.sort((a, b) => a - b);
  }
  return base;
}
