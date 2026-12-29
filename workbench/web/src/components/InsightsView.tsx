import { useCallback, useEffect, useRef, useState } from "react";
import { AlertCircle, ArrowUpRight, Clock, Coins, Gauge, Layers, Loader2, RefreshCw } from "lucide-react";
import { api } from "../api";
import type { InsightsData, Project, QuotaBucket } from "../types";
import { formatTokens, StatusBadge, timeAgo } from "./StatusBadge";
import { StarterBadge } from "./StarterBadge";

interface Props {
  projects: Project[];
  currentActor: string;
  onSelectTask: (taskId: string) => void;
}

export function formatDuration(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const remS = s % 60;
  if (m < 60) return remS > 0 ? `${m}m ${remS}s` : `${m}m`;
  const h = Math.floor(m / 60);
  const remM = m % 60;
  return remM > 0 ? `${h}h ${remM}m` : `${h}h`;
}

export function formatResetCountdown(iso: string): string {
  if (!iso) return "";
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return "";
  const diffSec = Math.floor((ts - Date.now()) / 1000);
  if (diffSec <= 0) return "resets soon";
  const mins = Math.floor(diffSec / 60);
  if (mins < 60) return `resets in ${Math.max(1, mins)}m`;
  const hrs = Math.floor(mins / 60);
  const remM = mins % 60;
  if (hrs < 24) return `resets in ${hrs}h ${remM}m`;
  const days = Math.floor(hrs / 24);
  const remH = hrs % 24;
  return `resets in ${days}d ${remH}h`;
}

function formatResetClock(iso: string): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const diffHrs = (d.getTime() - Date.now()) / 3_600_000;
  if (diffHrs < 20) {
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }
  return d.toLocaleDateString([], { weekday: "short", hour: "2-digit", minute: "2-digit" });
}

function barTone(remainingPct: number | null): string {
  if (remainingPct === null) return "bg-zinc-600";
  if (remainingPct <= 10) return "bg-rose-400";
  if (remainingPct <= 25) return "bg-amber-400";
  return "bg-emerald-400/90";
}

function pctTone(remainingPct: number | null): string {
  if (remainingPct === null) return "text-zinc-500";
  if (remainingPct <= 10) return "text-rose-300";
  if (remainingPct <= 25) return "text-amber-300";
  return "text-zinc-100";
}

function QuotaBar({ bucket }: { bucket: QuotaBucket }) {
  const rem = bucket.remaining_pct;
  const width = rem === null ? 0 : Math.max(0, Math.min(100, rem));
  const countdown = formatResetCountdown(bucket.reset_time);
  const clock = formatResetClock(bucket.reset_time);

  return (
    <div className="space-y-1">
      <div className="flex items-center justify-between gap-2 text-xs">
        <span className="text-zinc-400">{bucket.label}</span>
        <div className="flex items-center gap-2 tabular-nums">
          {countdown && (
            <span className="text-[11px] text-zinc-500" title={clock ? `Resets ${clock}` : undefined}>
              {countdown}
              {clock ? ` · ${clock}` : ""}
            </span>
          )}
          <span className={`font-mono font-medium ${pctTone(rem)}`}>
            {rem === null ? "—" : `${Math.round(rem)}% left`}
          </span>
        </div>
      </div>
      <div className="h-1.5 w-full rounded-full bg-zinc-900 overflow-hidden">
        <div className={`h-full rounded-full transition-all duration-500 ${barTone(rem)}`} style={{ width: `${width}%` }} />
      </div>
    </div>
  );
}

export function InsightsView({ projects, currentActor, onSelectTask }: Props) {
  const [days, setDays] = useState<number | null>(30);
  const [projectId, setProjectId] = useState<string>("");
  const [data, setData] = useState<InsightsData | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");
  const loadSeqRef = useRef(0);
  const hasDataRef = useRef(false);

  const load = useCallback(
    async (forceRefresh = false) => {
      const seq = ++loadSeqRef.current;
      if (forceRefresh) setRefreshing(true);
      else if (!hasDataRef.current) setLoading(true);
      setError("");
      try {
        const res = await api.insights({
          days,
          projectId: projectId || null,
          refresh: forceRefresh,
        });
        if (seq !== loadSeqRef.current) return;
        hasDataRef.current = true;
        setData(res);
      } catch (e: unknown) {
        if (seq !== loadSeqRef.current) return;
        setError(e instanceof Error ? e.message : "Failed to load insights");
      } finally {
        if (seq === loadSeqRef.current) {
          setLoading(false);
          setRefreshing(false);
        }
      }
    },
    [days, projectId]
  );

  useEffect(() => {
    load(false);
  }, [load]);

  if (loading && !data) {
    return (
      <div className="flex-1 flex items-center justify-center text-zinc-500 text-sm py-20">
        <Loader2 className="w-4 h-4 animate-spin mr-2" /> Loading account usage & sprint insights…
      </div>
    );
  }

  if (!data) {
    return (
      <div className="max-w-5xl mx-auto px-4 sm:px-6 py-10">
        <div className="rounded-xl border border-rose-500/35 bg-rose-500/10 p-5 flex items-center justify-between gap-4 flex-wrap">
          <div className="flex items-start gap-2.5 text-xs text-rose-200">
            <AlertCircle className="w-4 h-4 text-rose-300 shrink-0 mt-0.5" />
            <div className="space-y-1">
              <div className="font-semibold text-rose-100">Could not load insights</div>
              <div>{error || "An unexpected error occurred while fetching usage data."}</div>
            </div>
          </div>
          <button
            type="button"
            onClick={() => load(true)}
            disabled={refreshing}
            className="inline-flex items-center gap-1.5 rounded-lg border border-rose-400/35 bg-rose-500/15 px-3 py-1.5 text-xs font-medium text-rose-100 hover:bg-rose-500/25 disabled:opacity-50"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${refreshing ? "animate-spin" : ""}`} />
            Retry
          </button>
        </div>
      </div>
    );
  }

  const { quotas, analytics } = data;
  const { summary, by_project, sprints, quick_ask } = analytics;
  const maxProjCost = Math.max(0.01, ...by_project.map((p) => p.estimated_cost_usd));

  return (
    <div className="max-w-5xl mx-auto px-4 sm:px-6 py-6 space-y-6">
      {/* Header */}
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div>
          <h1 className="text-lg font-semibold tracking-[-0.02em] text-zinc-100">Usage & Insights</h1>
          <p className="text-xs text-zinc-500 mt-0.5">
            Live account quotas, reset windows across providers, sprint runtimes, and API-equivalent value.
          </p>
        </div>
        <button
          onClick={() => load(true)}
          disabled={refreshing}
          className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-800 bg-zinc-900 px-3 py-1.5 text-xs text-zinc-300 hover:bg-zinc-800 disabled:opacity-50"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${refreshing ? "animate-spin" : ""}`} />
          Refresh quotas
        </button>
      </div>

      {error && (
        <div className="rounded-xl border border-rose-500/35 bg-rose-500/10 px-4 py-2.5 flex items-center justify-between gap-3 text-xs text-rose-200">
          <span className="inline-flex items-center gap-2 min-w-0">
            <AlertCircle className="w-3.5 h-3.5 text-rose-300 shrink-0" />
            <span className="truncate">{error}</span>
          </span>
          <button
            type="button"
            onClick={() => load(true)}
            disabled={refreshing}
            className="inline-flex items-center gap-1 rounded border border-rose-400/35 bg-rose-500/15 px-2.5 py-1 text-[11px] font-medium text-rose-100 hover:bg-rose-500/25 shrink-0"
          >
            Retry
          </button>
        </div>
      )}

      {/* Section 1: Live Account Quotas & Reset Windows */}
      <section className="space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="text-xs font-medium text-zinc-300">Provider Quotas & Reset Windows</h2>
          {quotas.fetched_at && (
            <span className="text-[11px] text-zinc-500">Updated {timeAgo(quotas.fetched_at)}</span>
          )}
        </div>

        <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
          {/* Antigravity (Gemini) */}
          <div className="rounded-xl border border-zinc-800/90 bg-[#111114] p-4 space-y-3.5">
            <div className="flex items-start justify-between gap-2">
              <div className="min-w-0">
                <div className="text-sm font-medium text-zinc-100">{quotas.agy.label}</div>
                <div className="text-[11px] text-zinc-500 truncate mt-0.5">
                  {quotas.agy.account || (quotas.agy.authenticated ? "Signed in" : "Not signed in")}
                </div>
              </div>
              <span
                className={`rounded-md border px-2 py-0.5 text-[11px] font-medium shrink-0 ${
                  quotas.agy.authenticated
                    ? "bg-emerald-500/10 text-emerald-300 border-emerald-500/25"
                    : "bg-zinc-900 text-zinc-400 border-zinc-800"
                }`}
              >
                {quotas.agy.authenticated ? "Active" : "Not signed in"}
              </span>
            </div>

            {quotas.agy.error && (
              <p className="text-xs text-amber-300/90">{quotas.agy.error}</p>
            )}

            {quotas.agy.groups.length > 0 ? (
              <div className="space-y-3.5">
                {quotas.agy.groups.map((g) => (
                  <div key={g.name} className="space-y-2">
                    <div className="text-[11px] font-medium text-zinc-400">{g.name}</div>
                    <div className="space-y-2">
                      {g.buckets.map((b) => (
                        <QuotaBar key={b.id || b.label} bucket={b} />
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            ) : !quotas.agy.error ? (
              <p className="text-xs text-zinc-500">No quota buckets reported yet.</p>
            ) : null}
          </div>

          {/* Claude Code (All Profiles) */}
          <div className="rounded-xl border border-zinc-800/90 bg-[#111114] p-4 space-y-3.5">
            <div className="flex items-start justify-between gap-2">
              <div>
                <div className="text-sm font-medium text-zinc-100">{quotas.claude.label}</div>
                <div className="text-[11px] text-zinc-500 mt-0.5">
                  {quotas.claude.accounts.length} configured {quotas.claude.accounts.length === 1 ? "profile" : "profiles"}
                </div>
              </div>
              <span
                className={`rounded-md border px-2 py-0.5 text-[11px] font-medium shrink-0 ${
                  quotas.claude.authenticated
                    ? "bg-emerald-500/10 text-emerald-300 border-emerald-500/25"
                    : "bg-zinc-900 text-zinc-400 border-zinc-800"
                }`}
              >
                {quotas.claude.authenticated ? "Connected" : "Not signed in"}
              </span>
            </div>

            {quotas.claude.accounts.length > 0 ? (
              <div className="space-y-3 divide-y divide-zinc-800/70">
                {quotas.claude.accounts.map((acc, idx) => (
                  <div key={acc.name} className={idx > 0 ? "pt-3 space-y-2" : "space-y-2"}>
                    <div className="flex items-center justify-between gap-2 text-xs">
                      <div className="flex items-center gap-2 min-w-0">
                        <span className="font-medium text-zinc-200">{acc.name}</span>
                        {acc.email && <span className="text-[11px] text-zinc-500 truncate">{acc.email}</span>}
                      </div>
                      {acc.plan && (
                        <span className="rounded bg-zinc-800/90 px-1.5 py-0.5 text-[10px] text-zinc-300 shrink-0">
                          {acc.plan}
                        </span>
                      )}
                    </div>
                    {acc.buckets.length > 0 ? (
                      <div className="space-y-2">
                        {acc.buckets.map((b) => (
                          <QuotaBar key={b.id} bucket={b} />
                        ))}
                      </div>
                    ) : (
                      <p className="text-[11px] text-zinc-500">
                        {acc.error || (acc.signed_in ? "No active window data" : "Not signed in")}
                      </p>
                    )}
                  </div>
                ))}
              </div>
            ) : (
              <p className="text-xs text-zinc-500">No Claude accounts signed in on this host.</p>
            )}
          </div>

          {/* OpenAI Codex (only full card if installed) */}
          {quotas.codex.installed && (
            <div className="rounded-xl border border-zinc-800/90 bg-[#111114] p-4 space-y-3 lg:col-span-2">
              <div className="flex items-center justify-between gap-2 flex-wrap">
                <div>
                  <div className="text-sm font-medium text-zinc-100">{quotas.codex.label}</div>
                  <div className="text-[11px] text-zinc-500 mt-0.5">
                    {quotas.codex.account || "Installed"}
                    {quotas.codex.last_seen_at ? ` · last session ${timeAgo(quotas.codex.last_seen_at)}` : ""}
                  </div>
                </div>
                {quotas.codex.credits_balance !== null && (
                  <span className="text-xs font-mono text-zinc-400">
                    Credits: ${quotas.codex.credits_balance}
                  </span>
                )}
              </div>
              {quotas.codex.buckets.length > 0 ? (
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  {quotas.codex.buckets.map((b) => (
                    <QuotaBar key={b.id} bucket={b} />
                  ))}
                </div>
              ) : (
                <p className="text-xs text-zinc-500">
                  {quotas.codex.error || "Rate-limit windows appear automatically after a Codex sprint runs."}
                </p>
              )}
            </div>
          )}
        </div>
      </section>

      {/* Section 2: Sprint Analytics & API Cost Equivalents */}
      <section className="space-y-4">
        <div className="flex items-center justify-between gap-3 flex-wrap">
          <h2 className="text-xs font-medium text-zinc-300">Sprint Performance & API-Equivalent Value</h2>
          <div className="flex items-center gap-2 flex-wrap">
            <select
              value={projectId}
              onChange={(e) => setProjectId(e.target.value)}
              className="rounded-lg border border-zinc-800 bg-zinc-950 px-2.5 py-1 text-xs text-zinc-200 focus:outline-none focus:border-zinc-600"
            >
              <option value="">All projects</option>
              {projects.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
            <div className="inline-flex items-center rounded-lg border border-zinc-800 bg-zinc-950 p-0.5 text-xs">
              {[
                { label: "24h", val: 1 },
                { label: "7d", val: 7 },
                { label: "30d", val: 30 },
                { label: "All", val: null },
              ].map((opt) => (
                <button
                  key={opt.label}
                  onClick={() => setDays(opt.val)}
                  className={`rounded-md px-2.5 py-1 text-xs font-medium transition ${
                    days === opt.val ? "bg-zinc-800 text-zinc-100" : "text-zinc-500 hover:text-zinc-300"
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          </div>
        </div>

        {/* 4 Quiet KPI Cards */}
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
          <div className="rounded-xl border border-zinc-800/90 bg-[#111114] p-4 space-y-1">
            <div className="flex items-center gap-1.5 text-[11px] text-zinc-500">
              <Layers className="w-3.5 h-3.5" /> Sprints
            </div>
            <div className="text-2xl font-semibold text-zinc-100 tabular-nums">{summary.total_runs}</div>
            <div className="text-[11px] text-zinc-500">
              {summary.completed_runs} completed
              {summary.active_runs > 0 ? ` · ${summary.active_runs} active` : ""}
              {summary.swarm_missions ? ` · ${summary.swarm_missions} swarm` : ""}
            </div>
          </div>

          <div className="rounded-xl border border-zinc-800/90 bg-[#111114] p-4 space-y-1">
            <div className="flex items-center gap-1.5 text-[11px] text-zinc-500">
              <Clock className="w-3.5 h-3.5" /> Avg Sprint Time
            </div>
            <div className="text-2xl font-semibold text-zinc-100 tabular-nums">
              {formatDuration(summary.avg_duration_seconds)}
            </div>
            <div className="text-[11px] text-zinc-500">
              Median {formatDuration(summary.median_duration_seconds)} · Total {formatDuration(summary.total_duration_seconds)}
            </div>
          </div>

          <div className="rounded-xl border border-zinc-800/90 bg-[#111114] p-4 space-y-1">
            <div className="flex items-center gap-1.5 text-[11px] text-zinc-500">
              <Coins className="w-3.5 h-3.5" /> API-Equiv Value
            </div>
            <div className="text-2xl font-semibold text-zinc-100 tabular-nums">
              ${summary.estimated_cost_usd.toFixed(2)}
            </div>
            <div className="text-[11px] text-zinc-500">
              ~${summary.avg_cost_usd.toFixed(2)} avg / sprint
            </div>
          </div>

          <div className="rounded-xl border border-zinc-800/90 bg-[#111114] p-4 space-y-1">
            <div className="flex items-center gap-1.5 text-[11px] text-zinc-500">
              <Gauge className="w-3.5 h-3.5" /> Token Volume
            </div>
            <div className="text-2xl font-semibold text-zinc-100 tabular-nums">
              {formatTokens(summary.total_tokens)}
            </div>
            <div className="text-[11px] text-zinc-500">
              {summary.cache_hit_pct > 0
                ? `${summary.cache_hit_pct}% cached input`
                : `${formatTokens(summary.output_tokens)} output`}
              {quick_ask && quick_ask.total_tokens > 0
                ? ` · +${formatTokens(quick_ask.total_tokens)} Quick Ask`
                : ""}
            </div>
          </div>
        </div>

        {/* Quick Ask Usage Row (shown only when Quick Ask has recorded activity) */}
        {quick_ask && (quick_ask.threads > 0 || quick_ask.total_tokens > 0) && (
          <div className="rounded-xl border border-zinc-800/80 bg-[#111114]/80 px-4 py-3 flex items-center justify-between gap-3 flex-wrap text-xs">
            <div className="flex items-center gap-2 text-zinc-300">
              <span className="font-medium">Quick Ask</span>
              <span className="text-zinc-500">
                {quick_ask.threads} {quick_ask.threads === 1 ? "thread" : "threads"}
              </span>
            </div>
            <div className="flex items-center gap-3 font-mono text-zinc-300 tabular-nums">
              <span>{formatTokens(quick_ask.total_tokens)} tok</span>
              <span className="text-zinc-500">·</span>
              <span>${quick_ask.estimated_cost_usd.toFixed(2)} est.</span>
            </div>
          </div>
        )}

        {/* Project Breakdown */}
        {by_project.length > 0 && (
          <div className="rounded-xl border border-zinc-800/90 bg-[#111114] p-4 space-y-3">
            <div className="text-xs font-medium text-zinc-300">By Project</div>
            <div className="space-y-2.5">
              {by_project.map((p) => {
                const pct = Math.max(4, Math.round((p.estimated_cost_usd / maxProjCost) * 100));
                return (
                  <div key={p.project_id} className="space-y-1">
                    <div className="flex items-center justify-between gap-2 text-xs">
                      <div className="flex items-center gap-2 min-w-0">
                        <span className="font-medium text-zinc-200 truncate">{p.project_name}</span>
                        <span className="text-[11px] text-zinc-500">
                          {p.runs} {p.runs === 1 ? "sprint" : "sprints"} · avg {formatDuration(p.avg_duration_seconds)}
                        </span>
                      </div>
                      <span className="font-mono text-zinc-200 tabular-nums shrink-0">
                        ${p.estimated_cost_usd.toFixed(2)}
                      </span>
                    </div>
                    <div className="h-1 w-full rounded-full bg-zinc-900 overflow-hidden">
                      <div className="h-full rounded-full bg-zinc-400/70" style={{ width: `${pct}%` }} />
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {/* Clickable Sprint Ledger */}
        <div className="rounded-xl border border-zinc-800/90 bg-[#111114] overflow-hidden">
          <div className="px-4 py-3 border-b border-zinc-800/70 flex items-center justify-between">
            <span className="text-xs font-medium text-zinc-300">Recent Sprints</span>
            <span className="text-[11px] text-zinc-500">Estimated at standard API token rates</span>
          </div>
          {sprints.length === 0 ? (
            <div className="p-8 text-center text-xs text-zinc-500">No sprints recorded in this time window.</div>
          ) : (
            <div className="divide-y divide-zinc-800/70">
              {sprints.map((s) => (
                <button
                  key={s.id}
                  onClick={() => onSelectTask(s.id)}
                  className="w-full px-4 py-3 flex items-center justify-between gap-3 hover:bg-zinc-900/70 transition text-left group"
                >
                  <div className="min-w-0 flex-1 space-y-0.5">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="text-xs font-medium text-zinc-100 group-hover:text-white truncate">
                        {s.title}
                      </span>
                      <span className="rounded bg-zinc-800/90 px-1.5 py-0.5 text-[10px] text-zinc-400 shrink-0">
                        {s.project_name}
                      </span>
                    </div>
                    <div className="flex items-center gap-x-2.5 gap-y-1 text-[11px] text-zinc-500 flex-wrap">
                      <StarterBadge
                        createdBy={s.created_by}
                        currentActor={currentActor}
                        variant="inline"
                      />
                      <span>·</span>
                      <span>{timeAgo(s.created_at)}</span>
                      <span>·</span>
                      <span className="font-mono">{formatTokens(s.total_tokens)} tok</span>
                      {s.cache_hit_pct > 0 && (
                        <>
                          <span>·</span>
                          <span>{s.cache_hit_pct}% cached</span>
                        </>
                      )}
                    </div>
                  </div>

                  <div className="flex items-center gap-3 shrink-0">
                    <div className="text-right tabular-nums">
                      <div className="text-xs font-mono text-zinc-200">${s.estimated_cost_usd.toFixed(2)}</div>
                      <div className="text-[11px] text-zinc-500">{formatDuration(s.duration_seconds)}</div>
                    </div>
                    <StatusBadge status={s.status} compact />
                    <ArrowUpRight className="w-3.5 h-3.5 text-zinc-600 group-hover:text-zinc-300" />
                  </div>
                </button>
              ))}
            </div>
          )}
        </div>
      </section>
    </div>
  );
}
