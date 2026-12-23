import {
  BarChart3,
  Bell,
  Command,
  FolderGit2,
  Layers,
  Plus,
  Settings as SettingsIcon,
  Wifi,
  WifiOff,
} from "lucide-react";
import { formatResetCountdown } from "./InsightsView";
import { SwarmLogo } from "./SwarmLogo";
import type { RouteState } from "../router";
import type { Project, ProviderQuotas } from "../types";

interface Props {
  hostname: string;
  actor: string;
  defaultBackend: string;
  connected: boolean;
  nav: RouteState["nav"];
  selectedProjectId: string | null;
  selectedTaskId: string | null;
  needsYouCount: number;
  globalSwarmingCount: number;
  totalTaskCount: number;
  projects: Project[];
  quotas: ProviderQuotas | null;
  onNavigateNeedsYou: () => void;
  onNavigateAll: () => void;
  onNavigateInsights: () => void;
  onNavigateSettings: () => void;
  onOpenProject: (projectId: string) => void;
  onOpenNewProject: () => void;
  onOpenPalette: () => void;
}

export function AppSidebar({
  hostname,
  actor,
  defaultBackend,
  connected,
  nav,
  selectedProjectId,
  selectedTaskId,
  needsYouCount,
  globalSwarmingCount,
  totalTaskCount,
  projects,
  quotas,
  onNavigateNeedsYou,
  onNavigateAll,
  onNavigateInsights,
  onNavigateSettings,
  onOpenProject,
  onOpenNewProject,
  onOpenPalette,
}: Props) {
  const gemBuckets = quotas?.agy?.groups?.[0]?.buckets || [];
  const b5h = gemBuckets.find((b) => b.window === "5h");
  const bWk = gemBuckets.find((b) => b.window === "weekly");
  const nextReset = formatResetCountdown(b5h?.reset_time || bWk?.reset_time || "");

  return (
    <div className="flex flex-col h-full bg-[#0c0c0f] border-r border-zinc-800/90 w-64 shrink-0">
      {/* Brand */}
      <div className="px-4 py-3.5 border-b border-zinc-800/80">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <SwarmLogo size={26} />
            <div>
              <div className="text-[14px] font-semibold tracking-[-0.02em] text-zinc-100 leading-none">
                Swarm
              </div>
              <div className="text-[10px] text-zinc-500 mt-1 font-mono">{hostname}</div>
            </div>
          </div>
          <button
            onClick={onOpenPalette}
            className="inline-flex items-center gap-0.5 rounded-md border border-zinc-800 bg-zinc-900/80 px-1.5 py-0.5 text-[10px] text-zinc-500 hover:text-zinc-200 font-mono transition"
            title="Command Palette (⌘K)"
          >
            <Command className="w-2.5 h-2.5" />K
          </button>
        </div>
      </div>

      {/* Primary nav */}
      <div className="p-2 space-y-0.5">
        <button
          onClick={onNavigateNeedsYou}
          className={`w-full flex items-center justify-between rounded-lg px-2.5 py-2 text-xs font-medium transition ${
            nav === "needs_you" && !selectedTaskId
              ? "bg-zinc-800/90 text-zinc-100"
              : "text-zinc-400 hover:text-zinc-200 hover:bg-zinc-900"
          }`}
        >
          <span className="inline-flex items-center gap-2">
            <Bell className={`w-3.5 h-3.5 ${needsYouCount > 0 ? "text-amber-400" : ""}`} />
            Needs You
          </span>
          {needsYouCount > 0 && (
            <span className="rounded-full bg-amber-500/20 border border-amber-500/40 px-1.5 py-0.2 text-[10px] font-semibold text-amber-300">
              {needsYouCount}
            </span>
          )}
        </button>

        <button
          onClick={onNavigateAll}
          className={`w-full flex items-center justify-between rounded-lg px-2.5 py-2 text-xs font-medium transition ${
            nav === "all" && !selectedTaskId
              ? "bg-zinc-800/90 text-zinc-100"
              : "text-zinc-400 hover:text-zinc-200 hover:bg-zinc-900"
          }`}
        >
          <span className="inline-flex items-center gap-2">
            <Layers className="w-3.5 h-3.5" />
            Activity
          </span>
          <span className="text-[11px] text-zinc-500 font-mono tabular-nums">
            {globalSwarmingCount > 0 ? `${globalSwarmingCount} live` : totalTaskCount}
          </span>
        </button>

        <button
          onClick={onNavigateInsights}
          className={`w-full flex items-center justify-between rounded-lg px-2.5 py-2 text-xs font-medium transition ${
            nav === "insights" && !selectedTaskId
              ? "bg-zinc-800/90 text-zinc-100"
              : "text-zinc-400 hover:text-zinc-200 hover:bg-zinc-900"
          }`}
        >
          <span className="inline-flex items-center gap-2">
            <BarChart3 className="w-3.5 h-3.5" />
            Usage & Insights
          </span>
        </button>
      </div>

      {/* Projects */}
      <div className="flex-1 overflow-y-auto px-2 pt-2">
        <div className="flex items-center justify-between px-2.5 mb-1.5">
          <span className="text-[10px] font-semibold uppercase tracking-wider text-zinc-500">
            Projects ({projects.length})
          </span>
          <button
            onClick={onOpenNewProject}
            className="rounded p-0.5 text-zinc-500 hover:text-emerald-400 hover:bg-zinc-800"
            title="Onboard or bootstrap project"
          >
            <Plus className="w-3.5 h-3.5" />
          </button>
        </div>

        <div className="space-y-0.5">
          {projects.map((p) => {
            const active = nav === "project" && selectedProjectId === p.id && !selectedTaskId;
            return (
              <button
                key={p.id}
                onClick={() => onOpenProject(p.id)}
                className={`w-full flex items-center justify-between rounded-lg px-2.5 py-2 text-xs transition group ${
                  active
                    ? "bg-zinc-800/90 text-zinc-100 font-medium"
                    : "text-zinc-400 hover:text-zinc-200 hover:bg-zinc-900"
                }`}
              >
                <span className="inline-flex items-center gap-2 min-w-0">
                  <FolderGit2 className="w-3.5 h-3.5 text-zinc-500 shrink-0" />
                  <span className="truncate">{p.name}</span>
                </span>
                <span className="inline-flex items-center gap-1.5 shrink-0">
                  {(p.needs_you_count || 0) > 0 && (
                    <span className="w-2 h-2 rounded-full bg-amber-400" title="Needs your input" />
                  )}
                  {(p.active_count || 0) > 0 && (
                    <span
                      className="inline-flex items-center gap-1 text-[10px] font-mono text-zinc-300 tabular-nums"
                      title="Running"
                    >
                      <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse" />
                      {p.active_count}
                    </span>
                  )}
                  {(p.ready_count || 0) > 0 && (
                    <span className="text-[10px] font-mono text-emerald-400">{p.ready_count}</span>
                  )}
                </span>
              </button>
            );
          })}
        </div>

        <button
          onClick={onOpenNewProject}
          className="mt-2 w-full flex items-center gap-2 rounded-lg border border-dashed border-zinc-800 px-2.5 py-2 text-xs text-zinc-500 hover:text-zinc-200 hover:border-zinc-700 transition"
        >
          <Plus className="w-3.5 h-3.5" /> Onboard / New Project
        </button>
      </div>

      {/* Footer */}
      <div className="border-t border-zinc-800/80 p-2 space-y-1.5">
        {(b5h || bWk) && (
          <button
            onClick={onNavigateInsights}
            className="w-full rounded-lg border border-zinc-800/80 bg-[#111114] px-2.5 py-2 text-left hover:border-zinc-700 transition space-y-1.5"
            title="View detailed account quotas & sprint costs"
          >
            <div className="flex items-center justify-between text-[10px]">
              <span className="text-zinc-400 font-medium">Quota remaining</span>
              {nextReset && <span className="text-zinc-500">{nextReset}</span>}
            </div>
            <div className="grid grid-cols-2 gap-2">
              {[b5h, bWk].filter(Boolean).map((b) => {
                const pct = b!.remaining_pct ?? 0;
                const bar = pct <= 10 ? "bg-rose-400" : pct <= 25 ? "bg-amber-400" : "bg-emerald-400/85";
                return (
                  <div key={b!.id} className="space-y-0.5">
                    <div className="flex items-center justify-between text-[10px] tabular-nums">
                      <span className="text-zinc-500">{b!.window === "5h" ? "5h" : "7d"}</span>
                      <span className="font-mono text-zinc-200">{Math.round(pct)}%</span>
                    </div>
                    <div className="h-1 rounded-full bg-zinc-900 overflow-hidden">
                      <div
                        className={`h-full rounded-full ${bar}`}
                        style={{ width: `${Math.max(0, Math.min(100, pct))}%` }}
                      />
                    </div>
                  </div>
                );
              })}
            </div>
          </button>
        )}

        <button
          onClick={onNavigateSettings}
          className={`w-full flex items-center justify-between rounded-lg px-2.5 py-2 text-xs font-medium transition ${
            nav === "settings" && !selectedTaskId
              ? "bg-zinc-800/90 text-zinc-100"
              : "text-zinc-400 hover:text-zinc-200 hover:bg-zinc-900"
          }`}
        >
          <span className="inline-flex items-center gap-2">
            <SettingsIcon className="w-3.5 h-3.5" />
            Settings & Backends
          </span>
          <span className="font-mono text-[10px] text-emerald-400">{defaultBackend}</span>
        </button>

        <div className="flex items-center justify-between px-2.5 py-1 text-[10px] text-zinc-500">
          <span className="inline-flex items-center gap-1.5">
            {connected ? (
              <>
                <Wifi className="w-3 h-3 text-emerald-500" /> Live
              </>
            ) : (
              <>
                <WifiOff className="w-3 h-3 text-amber-500" /> Reconnecting
              </>
            )}
          </span>
          <span className="truncate max-w-[120px] font-mono">{actor}</span>
        </div>
      </div>
    </div>
  );
}
