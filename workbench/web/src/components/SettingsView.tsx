import { useState } from "react";
import { CheckCircle2, Cpu, ExternalLink, KeyRound, Loader2, LogIn, RefreshCw, ShieldAlert } from "lucide-react";
import { api } from "../api";
import type { BackendStatus, HostHealth, Settings } from "../types";

interface Props {
  backends: BackendStatus[];
  settings: Settings;
  host: HostHealth;
  onRefresh: () => void;
}

export function SettingsView({ backends, settings, host, onRefresh }: Props) {
  const [defaultBackend, setDefaultBackend] = useState(settings.default_backend);
  const [defaultModel, setDefaultModel] = useState(settings.default_model);
  const [defaultEffort, setDefaultEffort] = useState(settings.default_effort);
  const [maxParallel, setMaxParallel] = useState(settings.max_parallel_tasks || 6);
  const [autoClarify, setAutoClarify] = useState(settings.auto_clarify);
  const [autoDecompose, setAutoDecompose] = useState(settings.auto_decompose ?? true);
  const [saving, setSaving] = useState(false);

  // agy login state
  const [loginUrl, setLoginUrl] = useState(backends.find((b) => b.id === "agy")?.login_pending_url || "");
  const [authCode, setAuthCode] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [authBusy, setAuthBusy] = useState(false);
  const [authMsg, setAuthMsg] = useState("");

  const agyBackend = backends.find((b) => b.id === "agy");
  const agySignedIn = Boolean(agyBackend?.authenticated);
  const activeB = backends.find((b) => b.id === defaultBackend);

  async function saveGlobal() {
    setSaving(true);
    try {
      await api.updateSettings({
        default_backend: defaultBackend,
        default_model: defaultModel,
        default_effort: defaultEffort,
        max_parallel_tasks: maxParallel,
        auto_clarify: autoClarify,
        auto_decompose: autoDecompose,
      });
      onRefresh();
    } finally {
      setSaving(false);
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
        onRefresh();
      } else {
        setAuthMsg(res.error || res.output || "Sign-in failed");
      }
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
      onRefresh();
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
          onClick={onRefresh}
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
        <h2 className="text-sm font-semibold text-zinc-100">Global Defaults</h2>
        <div className="grid grid-cols-1 sm:grid-cols-4 gap-3">
          <div className="space-y-1">
            <label className="text-xs text-zinc-400">Default Backend</label>
            <select
              value={defaultBackend}
              onChange={(e) => {
                setDefaultBackend(e.target.value);
                setDefaultModel("");
              }}
              className="w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-2 text-sm text-zinc-100"
            >
              {backends.map((b) => (
                <option key={b.id} value={b.id}>
                  {b.label}
                </option>
              ))}
            </select>
          </div>
          <div className="space-y-1">
            <label className="text-xs text-zinc-400">Default Model</label>
            <select
              value={defaultModel}
              onChange={(e) => setDefaultModel(e.target.value)}
              className="w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-2 text-sm text-zinc-100"
            >
              <option value="">Backend Default</option>
              {(activeB?.models || []).map((m) => (
                <option key={m.id} value={m.id}>
                  {m.label}
                </option>
              ))}
            </select>
          </div>
          <div className="space-y-1">
            <label className="text-xs text-zinc-400">Reasoning Effort</label>
            <select
              value={defaultEffort}
              onChange={(e) => setDefaultEffort(e.target.value)}
              className="w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-2 text-sm text-zinc-100"
            >
              <option value="low">Low (fastest)</option>
              <option value="medium">Medium</option>
              <option value="high">High (recommended)</option>
              <option value="xhigh">Extra High</option>
            </select>
          </div>
          <div className="space-y-1">
            <label className="text-xs text-zinc-400">Max Parallel Agents</label>
            <select
              value={maxParallel}
              onChange={(e) => setMaxParallel(Number(e.target.value))}
              className="w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-2 text-sm text-zinc-100"
            >
              {[2, 4, 6, 8, 12, 16].map((n) => (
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
              type="checkbox"
              checked={autoDecompose}
              onChange={(e) => setAutoDecompose(e.target.checked)}
              className="rounded border-zinc-700 bg-zinc-900 accent-zinc-100"
            />
            Split large multi-part requests into parallel worktrees (2–5 agents)
          </label>

          <label className="flex items-center gap-2 text-xs text-zinc-300 cursor-pointer">
            <input
              type="checkbox"
              checked={autoClarify}
              onChange={(e) => setAutoClarify(e.target.checked)}
              className="rounded border-zinc-700 bg-zinc-900 accent-zinc-100"
            />
            Run fast clarification check before editing (asks only if genuinely ambiguous)
          </label>
        </div>

        <div>
          <button
            onClick={saveGlobal}
            disabled={saving}
            className="rounded-lg bg-zinc-100 px-4 py-1.5 text-xs font-semibold text-zinc-950 hover:bg-white disabled:opacity-40"
          >
            {saving ? "Saving..." : "Save Defaults"}
          </button>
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
