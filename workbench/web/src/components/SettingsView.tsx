import { useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  Check,
  CheckCircle2,
  Cpu,
  ExternalLink,
  KeyRound,
  Loader2,
  LogIn,
  RefreshCw,
  ShieldAlert,
} from "lucide-react";
import { api } from "../api";
import type { BackendStatus, HostHealth, Settings } from "../types";
import {
  areGlobalDefaultsEqual,
  extractGlobalDefaults,
  getBackendOptions,
  getEffortOptions,
  getModelOptionsForBackend,
  getParallelAgentOptions,
  reconcileGlobalDefaults,
  type GlobalDefaultsDraft,
} from "./settingsHelpers";

interface Props {
  backends: BackendStatus[];
  settings: Settings;
  host: HostHealth;
  onRefresh: () => void | Promise<void>;
  onSettingsSaved: (settings: Settings, meta?: { version?: number; epoch?: string }) => void;
  onSaveError?: (message: string) => void;
}

export function SettingsView({
  backends,
  settings,
  host,
  onRefresh,
  onSettingsSaved,
  onSaveError,
}: Props) {
  const [formState, setFormState] = useState<{
    draft: GlobalDefaultsDraft;
    baseline: GlobalDefaultsDraft;
  }>(() => {
    const initial = extractGlobalDefaults(settings);
    return { draft: initial, baseline: initial };
  });
  const formStateRef = useRef(formState);
  formStateRef.current = formState;

  const [saving, setSaving] = useState(false);
  const savingRef = useRef(false);
  const [saveError, setSaveError] = useState("");
  const [savedNotice, setSavedNotice] = useState(false);
  const savedTimerRef = useRef<number | null>(null);
  const mountedRef = useRef(true);

  // agy login state
  const [loginUrl, setLoginUrl] = useState(backends.find((b) => b.id === "agy")?.login_pending_url || "");
  const [authCode, setAuthCode] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [authBusy, setAuthBusy] = useState(false);
  const [authMsg, setAuthMsg] = useState("");

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (savedTimerRef.current !== null) {
        window.clearTimeout(savedTimerRef.current);
        savedTimerRef.current = null;
      }
    };
  }, []);

  // Reconcile incoming authoritative server settings without clobbering in-progress edits
  useEffect(() => {
    const incoming = extractGlobalDefaults(settings);
    setFormState((prev) => {
      const next = reconcileGlobalDefaults(prev.draft, prev.baseline, incoming);
      if (next.draft === prev.draft && next.baseline === prev.baseline) {
        return prev;
      }
      return next;
    });
  }, [settings]);

  const { draft, baseline } = formState;
  const isDirty = !areGlobalDefaultsEqual(draft, baseline);

  const agyBackend = backends.find((b) => b.id === "agy");
  const agySignedIn = Boolean(agyBackend?.authenticated);
  const backendOptions = getBackendOptions(backends, draft.default_backend);
  const modelOptions = getModelOptionsForBackend(backends, draft.default_backend, draft.default_model);
  const effortOptions = getEffortOptions(draft.default_effort);
  const parallelOptions = getParallelAgentOptions(draft.max_parallel_tasks);

  function updateDraft(patch: Partial<GlobalDefaultsDraft>) {
    setSaveError("");
    setSavedNotice(false);
    if (savedTimerRef.current !== null) {
      window.clearTimeout(savedTimerRef.current);
      savedTimerRef.current = null;
    }
    setFormState((prev) => ({
      ...prev,
      draft: { ...prev.draft, ...patch },
    }));
  }

  function resetDraft() {
    setSaveError("");
    setSavedNotice(false);
    setFormState((prev) => ({
      ...prev,
      draft: prev.baseline,
    }));
  }

  async function saveGlobal() {
    if (savingRef.current) return;
    const submitted = formStateRef.current.draft;
    savingRef.current = true;
    setSaving(true);
    setSaveError("");
    setSavedNotice(false);
    if (savedTimerRef.current !== null) {
      window.clearTimeout(savedTimerRef.current);
      savedTimerRef.current = null;
    }
    try {
      const res = await api.updateSettings({
        default_backend: submitted.default_backend,
        default_model: submitted.default_model,
        default_effort: submitted.default_effort,
        max_parallel_tasks: submitted.max_parallel_tasks,
        auto_clarify: submitted.auto_clarify,
        auto_decompose: submitted.auto_decompose,
      });
      // Immediately sync authoritative server settings into top-level App state,
      // even if the user navigated away while the save request was in flight.
      onSettingsSaved(res.settings, {
        version: res.settings_version,
        epoch: res.settings_epoch,
      });
      if (!mountedRef.current) return;
      const saved = extractGlobalDefaults(res.settings);
      setFormState((prev) => reconcileGlobalDefaults(prev.draft, submitted, saved));
      setSavedNotice(true);
      savedTimerRef.current = window.setTimeout(() => {
        savedTimerRef.current = null;
        if (mountedRef.current) {
          setSavedNotice(false);
        }
      }, 4000);
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to save global defaults";
      if (!mountedRef.current) {
        onSaveError?.(msg);
        return;
      }
      setSaveError(msg);
    } finally {
      savingRef.current = false;
      if (mountedRef.current) {
        setSaving(false);
      }
    }
  }

  async function startAgyLogin() {
    setAuthBusy(true);
    setAuthMsg("");
    try {
      const res = await api.agyStartLogin();
      if (res.url) {
        setLoginUrl(res.url);
        setAuthMsg("Open the link below in your browser, sign in, and paste the authorization code here.");
      } else {
        setAuthMsg(res.output || res.error || "Could not start agy login");
      }
    } catch (err: unknown) {
      setAuthMsg(err instanceof Error ? err.message : "Could not start agy login");
    } finally {
      setAuthBusy(false);
    }
  }

  async function submitAgyCode() {
    if (!authCode.trim()) return;
    setAuthBusy(true);
    setAuthMsg("");
    try {
      const res = await api.agySubmitCode(authCode.trim());
      if (res.ok) {
        setLoginUrl("");
        setAuthCode("");
        setAuthMsg("Signed into Antigravity CLI successfully!");
        await onRefresh();
      } else {
        setAuthMsg(res.error || res.output || "Sign-in failed");
      }
    } catch (err: unknown) {
      setAuthMsg(err instanceof Error ? err.message : "Sign-in failed");
    } finally {
      setAuthBusy(false);
    }
  }

  async function saveApiKey() {
    setAuthBusy(true);
    try {
      await api.agySetApiKey(apiKey);
      setApiKey("");
      setAuthMsg(apiKey ? "Configured GEMINI_API_KEY for agy." : "Cleared GEMINI_API_KEY mode.");
      await onRefresh();
    } catch (err: unknown) {
      setAuthMsg(err instanceof Error ? err.message : "Failed to update GEMINI_API_KEY");
    } finally {
      setAuthBusy(false);
    }
  }

  return (
    <div className="max-w-4xl mx-auto p-6 space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-lg font-semibold text-zinc-100">Settings</h1>
          <p className="text-xs text-zinc-500 mt-0.5">
            Model backends, concurrency defaults, and host health.
          </p>
        </div>
        <button
          onClick={() => void onRefresh()}
          className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-800 bg-zinc-900 px-3 py-1.5 text-xs text-zinc-300 hover:bg-zinc-800"
        >
          <RefreshCw className="w-3.5 h-3.5" /> Refresh Status
        </button>
      </div>

      {/* Backends Grid */}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
        {backends.map((b) => (
          <div key={b.id} className="rounded-xl border border-zinc-800 bg-[#111114] p-4 space-y-2.5">
            <div className="flex items-center justify-between">
              <span className="font-semibold text-sm text-zinc-100">{b.label}</span>
              {b.installed && b.authenticated ? (
                <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/15 border border-emerald-500/30 px-2 py-0.5 text-[11px] text-emerald-300">
                  <CheckCircle2 className="w-3 h-3" /> Ready
                </span>
              ) : (
                <span className="inline-flex items-center gap-1 rounded-full bg-amber-500/15 border border-amber-500/30 px-2 py-0.5 text-[11px] text-amber-300">
                  <ShieldAlert className="w-3 h-3" /> {b.installed ? "Sign in" : "Missing"}
                </span>
              )}
            </div>
            <div className="text-xs font-mono text-zinc-500 space-y-0.5">
              <div>Version: {b.version || "—"}</div>
              <div className="truncate" title={b.auth_detail}>Auth: {b.auth_detail || "—"}</div>
              <div>Models: {b.models.length}</div>
            </div>
          </div>
        ))}
      </div>

      {/* Antigravity CLI Sign-in Panel */}
      <div className="rounded-xl border border-zinc-800 bg-[#111114] p-5 space-y-4">
        <div className="flex items-center justify-between flex-wrap gap-2">
          <div>
            <h2 className="text-sm font-semibold text-zinc-100">Antigravity CLI (agy)</h2>
            <p className="text-xs text-zinc-500 mt-0.5">
              Sign in with your Google Account (Personal, Pro/Ultra, Workspace) or use a Gemini API key.
            </p>
          </div>
          <button
            onClick={startAgyLogin}
            disabled={authBusy}
            className={
              agySignedIn
                ? "inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3.5 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-800 disabled:opacity-40"
                : "inline-flex items-center gap-1.5 rounded-lg bg-emerald-500 px-3.5 py-1.5 text-xs font-semibold text-zinc-950 hover:bg-emerald-400 disabled:opacity-40"
            }
          >
            {authBusy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <LogIn className="w-3.5 h-3.5" />}
            {agySignedIn ? "Switch account / Re-sign in" : "Sign in with Google"}
          </button>
        </div>

        {loginUrl && (
          <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/5 p-3.5 space-y-3">
            <a
              href={loginUrl}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1.5 text-xs font-medium text-emerald-300 hover:text-emerald-200 underline break-all"
            >
              Open Google Sign-In Page <ExternalLink className="w-3.5 h-3.5 shrink-0" />
            </a>
            <div className="flex gap-2">
              <input
                value={authCode}
                onChange={(e) => setAuthCode(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && submitAgyCode()}
                placeholder="Paste authorization code from browser..."
                className="flex-1 rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-1.5 text-xs text-zinc-100 font-mono"
              />
              <button
                onClick={submitAgyCode}
                disabled={!authCode.trim() || authBusy}
                className="rounded-lg bg-zinc-100 px-3.5 py-1.5 text-xs font-semibold text-zinc-950 hover:bg-white disabled:opacity-40"
              >
                Complete Sign-In
              </button>
            </div>
          </div>
        )}

        <div className="border-t border-zinc-800/80 pt-3.5 flex flex-wrap items-center gap-2">
          <KeyRound className="w-3.5 h-3.5 text-zinc-500" />
          <input
            type="password"
            value={apiKey}
            onChange={(e) => setApiKey(e.target.value)}
            placeholder="Or set GEMINI_API_KEY directly..."
            className="flex-1 min-w-[220px] rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-1.5 text-xs text-zinc-100 font-mono"
          />
          <button
            onClick={saveApiKey}
            disabled={authBusy}
            className="rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs text-zinc-200 hover:bg-zinc-800"
          >
            {apiKey ? "Save API Key" : "Clear API Key"}
          </button>
        </div>

        {authMsg && <p className="text-xs text-zinc-300 font-mono whitespace-pre-wrap">{authMsg}</p>}
      </div>

      {/* Global Defaults */}
      <div className="rounded-xl border border-zinc-800 bg-[#111114] p-5 space-y-4">
        <div className="flex items-center justify-between gap-2 flex-wrap">
          <h2 className="text-sm font-semibold text-zinc-100">Global Defaults</h2>
          {isDirty && (
            <span className="text-[11px] font-medium text-amber-300">
              Unsaved changes
            </span>
          )}
        </div>
        <div className="grid grid-cols-1 sm:grid-cols-4 gap-3">
          <div className="space-y-1">
            <label htmlFor="global-default-backend" className="text-xs text-zinc-400">
              Default Backend
            </label>
            <select
              id="global-default-backend"
              value={draft.default_backend}
              onChange={(e) => {
                updateDraft({
                  default_backend: e.target.value,
                  default_model: "",
                });
              }}
              className="w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-2 text-sm text-zinc-100"
            >
              {backendOptions.map((b) => (
                <option key={b.id} value={b.id}>
                  {b.label}
                </option>
              ))}
            </select>
          </div>
          <div className="space-y-1">
            <label htmlFor="global-default-model" className="text-xs text-zinc-400">
              Default Model
            </label>
            <select
              id="global-default-model"
              value={draft.default_model}
              onChange={(e) => updateDraft({ default_model: e.target.value })}
              className="w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-2 text-sm text-zinc-100"
            >
              <option value="">Backend Default</option>
              {modelOptions.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.label}
                </option>
              ))}
            </select>
          </div>
          <div className="space-y-1">
            <label htmlFor="global-default-effort" className="text-xs text-zinc-400">
              Reasoning Effort
            </label>
            <select
              id="global-default-effort"
              value={draft.default_effort}
              onChange={(e) => updateDraft({ default_effort: e.target.value })}
              className="w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-2 text-sm text-zinc-100"
            >
              {effortOptions.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </select>
          </div>
          <div className="space-y-1">
            <label htmlFor="global-max-parallel" className="text-xs text-zinc-400">
              Max Parallel Agents
            </label>
            <select
              id="global-max-parallel"
              value={draft.max_parallel_tasks}
              onChange={(e) => updateDraft({ max_parallel_tasks: Number(e.target.value) })}
              className="w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-2 text-sm text-zinc-100"
            >
              {parallelOptions.map((n) => (
                <option key={n} value={n}>
                  {n} concurrent agents
                </option>
              ))}
            </select>
          </div>
        </div>

        <div className="space-y-2.5 pt-1">
          <label className="flex items-center gap-2 text-xs text-zinc-300 cursor-pointer">
            <input
              id="global-auto-decompose"
              type="checkbox"
              checked={draft.auto_decompose}
              onChange={(e) => updateDraft({ auto_decompose: e.target.checked })}
              className="rounded border-zinc-700 bg-zinc-900 accent-zinc-100"
            />
            Split large multi-part requests into parallel worktrees (2–5 agents)
          </label>

          <label className="flex items-center gap-2 text-xs text-zinc-300 cursor-pointer">
            <input
              id="global-auto-clarify"
              type="checkbox"
              checked={draft.auto_clarify}
              onChange={(e) => updateDraft({ auto_clarify: e.target.checked })}
              className="rounded border-zinc-700 bg-zinc-900 accent-zinc-100"
            />
            Run fast clarification check before editing (asks only if genuinely ambiguous)
          </label>
        </div>

        {saveError && (
          <div
            role="alert"
            className="flex items-center gap-2 rounded-lg border border-rose-500/35 bg-rose-500/10 px-3 py-2 text-xs text-rose-200"
          >
            <AlertCircle className="w-3.5 h-3.5 text-rose-300 shrink-0" />
            <span>{saveError}</span>
          </div>
        )}

        <div className="flex items-center gap-3 flex-wrap">
          <button
            type="button"
            onClick={saveGlobal}
            disabled={saving}
            className="inline-flex items-center gap-1.5 rounded-lg bg-zinc-100 px-4 py-1.5 text-xs font-semibold text-zinc-950 hover:bg-white disabled:opacity-40"
          >
            {saving && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
            {saving ? "Saving..." : "Save Defaults"}
          </button>

          {isDirty && !saving && (
            <button
              type="button"
              onClick={resetDraft}
              className="rounded-lg border border-zinc-800 bg-zinc-900 px-3 py-1.5 text-xs text-zinc-400 hover:text-zinc-200 hover:bg-zinc-800"
            >
              Reset
            </button>
          )}

          {savedNotice && !isDirty && !saveError && (
            <span
              role="status"
              data-settings-saved="true"
              className="inline-flex items-center gap-1 text-xs font-medium text-emerald-300"
            >
              <Check className="w-3.5 h-3.5" /> Defaults saved
            </span>
          )}
        </div>
      </div>

      {/* Host Health */}
      <div className="rounded-xl border border-zinc-800 bg-[#111114] p-5 space-y-2">
        <div className="flex items-center gap-2 text-sm font-semibold text-zinc-100">
          <Cpu className="w-4 h-4 text-zinc-400" /> Host Health — {host.hostname}
        </div>
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 pt-2 text-xs">
          <div className="rounded-lg bg-zinc-950 border border-zinc-800/80 p-3">
            <div className="text-zinc-500">System</div>
            <div className="text-zinc-200 font-mono mt-1">{host.arch} · {host.cpus} CPUs</div>
          </div>
          <div className="rounded-lg bg-zinc-950 border border-zinc-800/80 p-3">
            <div className="text-zinc-500">Load Avg</div>
            <div className="text-zinc-200 font-mono mt-1">{host.load.join(" / ")}</div>
          </div>
          <div className="rounded-lg bg-zinc-950 border border-zinc-800/80 p-3">
            <div className="text-zinc-500">Free Disk</div>
            <div className="text-zinc-200 font-mono mt-1">{host.disk_free_gb} GB</div>
          </div>
          <div className="rounded-lg bg-zinc-950 border border-zinc-800/80 p-3">
            <div className="text-zinc-500">Disk Used</div>
            <div className="text-zinc-200 font-mono mt-1">{host.disk_used_pct}%</div>
          </div>
        </div>
      </div>
    </div>
  );
}
