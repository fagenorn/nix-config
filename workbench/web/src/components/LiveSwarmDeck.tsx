import { useState } from "react";
import { ArrowUpRight, Loader2, Square } from "lucide-react";
import type { Task, ToolEvent } from "../types";
import { ACTIVE_STATUSES, StatusBadge, StatusDot, timeAgo } from "./StatusBadge";
import { humanizePhase, humanizeTool } from "./humanize";

interface ActiveMissionGroup {
  mission: Task;
  workers: Task[];
}

interface Props {
  activeAgents: Task[];
  activeMissions: ActiveMissionGroup[];
  taskById: Map<string, Task>;
  showProjectBadge: boolean;
  liveTextByTask: Record<string, string>;
  liveToolsByTask: Record<string, ToolEvent[]>;
  lastToolByTask: Record<string, ToolEvent>;
  onInspect: (taskId: string) => void;
  onStop: (taskId: string) => Promise<void>;
}

function cleanPreviewLine(text: string): string {
  const clean = text
    .replace(/```[\s\S]*?```/g, "")
    .replace(/[#*_`]/g, "")
    .replace(/\s+/g, " ")
    .trim();
  if (!clean) return "";
  if (clean.length <= 140) return clean;
  return `${clean.slice(0, 140).trimEnd()}…`;
}

export function LiveSwarmDeck({
  activeAgents,
  activeMissions,
  taskById,
  showProjectBadge,
  liveTextByTask,
  liveToolsByTask,
  lastToolByTask,
  onInspect,
  onStop,
}: Props) {
  const [stoppingIds, setStoppingIds] = useState<Record<string, boolean>>({});

  if (activeAgents.length === 0 && activeMissions.length === 0) return null;

  async function handleStop(taskId: string) {
    setStoppingIds((p) => ({ ...p, [taskId]: true }));
    try {
      await onStop(taskId);
    } finally {
      setStoppingIds((p) => {
        const next = { ...p };
        delete next[taskId];
        return next;
      });
    }
  }

  return (
    <section className="space-y-3">
      {/* Quiet Section Header */}
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2">
          <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse" />
          <h2 className="text-xs font-medium text-zinc-300">In progress</h2>
          <span className="text-xs text-zinc-500 tabular-nums">
            {activeAgents.length} active
          </span>
        </div>
      </div>

      {/* Parallel Parent Progress Strips */}
      {activeMissions.length > 0 && (
        <div className="space-y-2">
          {activeMissions.map(({ mission, workers }) => {
            const total = workers.length;
            const readyCount = workers.filter((w) => w.status === "ready" || w.status === "shipped").length;
            const runningCount = workers.filter((w) => ACTIVE_STATUSES.includes(w.status)).length;
            const failedCount = workers.filter((w) => w.status === "failed").length;
            const donePct = total > 0 ? Math.round((readyCount / total) * 100) : 0;
            const activePct = total > 0 ? Math.round((runningCount / total) * 100) : 0;

            return (
              <div
                key={mission.id}
                className="rounded-xl border border-zinc-800/90 bg-[#111114] px-4 py-3 space-y-2"
              >
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <div className="flex items-center gap-2 min-w-0">
                    <button
                      onClick={() => onInspect(mission.id)}
                      className="text-xs font-medium text-zinc-100 hover:text-white truncate text-left"
                    >
                      {mission.title}
                    </button>
                    <StatusBadge status={mission.status} compact />
                  </div>
                  <div className="flex items-center gap-3 shrink-0">
                    <span className="text-[11px] text-zinc-400 tabular-nums">
                      {readyCount} of {total} complete
                      {failedCount > 0 && <span className="text-rose-400 ml-1.5">· {failedCount} need attention</span>}
                    </span>
                    <button
                      onClick={() => onInspect(mission.id)}
                      className="inline-flex items-center gap-1 text-[11px] text-zinc-400 hover:text-zinc-100 transition"
                    >
                      Open <ArrowUpRight className="w-3 h-3" />
                    </button>
                  </div>
                </div>
                <div className="h-1 w-full rounded-full bg-zinc-900 overflow-hidden flex">
                  {donePct > 0 && (
                    <div
                      className="h-full bg-emerald-400/90 transition-all duration-500"
                      style={{ width: `${donePct}%` }}
                    />
                  )}
                  {activePct > 0 && (
                    <div
                      className="h-full bg-zinc-400/50 transition-all duration-500"
                      style={{ width: `${Math.min(100 - donePct, activePct)}%` }}
                    />
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Parallel Active Cards Grid */}
      {activeAgents.length > 0 && (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
          {activeAgents.map((t) => {
            const parent = t.parent_task_id ? taskById.get(t.parent_task_id) : undefined;
            const activeTools = liveToolsByTask[t.id] || [];
            const latestTool = activeTools[activeTools.length - 1] || lastToolByTask[t.id];
            const activityLine = latestTool ? humanizeTool(latestTool) : humanizePhase(t.status);
            const preview = cleanPreviewLine(liveTextByTask[t.id] || "");
            const isStopping = Boolean(stoppingIds[t.id]);

            return (
              <div
                key={t.id}
                className="rounded-xl border border-zinc-800/90 hover:border-zinc-700 bg-[#111114] p-3.5 flex flex-col justify-between gap-2.5 transition-colors"
              >
                {/* Header */}
                <div className="space-y-1">
                  <div className="flex items-start justify-between gap-2">
                    <button
                      onClick={() => onInspect(t.id)}
                      className="flex items-center gap-2 min-w-0 text-left group"
                    >
                      <StatusDot status={t.status} />
                      <span className="text-[13px] font-medium text-zinc-100 group-hover:text-white truncate">
                        {t.title}
                      </span>
                    </button>
                    <StatusBadge status={t.status} compact />
                  </div>

                  {/* Quiet Context */}
                  {(showProjectBadge || parent) && (
                    <div className="flex items-center gap-2 flex-wrap text-[11px] text-zinc-500 pl-3.5">
                      {showProjectBadge && t.project_name && (
                        <span className="text-zinc-400 font-medium">{t.project_name}</span>
                      )}
                      {parent && (
                        <button
                          onClick={() => onInspect(parent.id)}
                          className="text-zinc-500 hover:text-zinc-300 truncate max-w-[200px]"
                          title={parent.title}
                        >
                          ↳ {parent.title}
                        </button>
                      )}
                    </div>
                  )}
                </div>

                {/* Plain-English Current Activity */}
                <div className="rounded-lg border border-zinc-800/70 bg-[#0b0b0e] px-2.5 py-2 flex items-center gap-2 text-xs min-w-0">
                  <Loader2 className="w-3 h-3 text-zinc-400 animate-spin shrink-0" />
                  <span className="text-zinc-300 truncate">{activityLine}</span>
                </div>

                {/* Optional Plain-English Progress Excerpt */}
                {preview && (
                  <p className="text-[11px] leading-relaxed text-zinc-500 line-clamp-2 px-0.5">
                    {preview}
                  </p>
                )}

                {/* Footer */}
                <div className="flex items-center justify-between gap-2 pt-0.5">
                  <span className="text-[11px] text-zinc-500">
                    Started {timeAgo(t.started_at || t.updated_at)}
                  </span>

                  <div className="flex items-center gap-1.5">
                    <button
                      onClick={() => onInspect(t.id)}
                      className="inline-flex items-center gap-1 rounded-md border border-zinc-800 bg-zinc-900 px-2.5 py-1 text-[11px] font-medium text-zinc-300 hover:bg-zinc-800 hover:text-zinc-100 transition"
                    >
                      View <ArrowUpRight className="w-3 h-3" />
                    </button>
                    <button
                      onClick={() => handleStop(t.id)}
                      disabled={isStopping}
                      className="inline-flex items-center gap-1 rounded-md border border-zinc-800 px-2 py-1 text-[11px] font-medium text-zinc-400 hover:text-rose-300 hover:border-rose-500/30 disabled:opacity-50 transition"
                      title="Pause"
                    >
                      {isStopping ? (
                        <Loader2 className="w-3 h-3 animate-spin" />
                      ) : (
                        <Square className="w-2.5 h-2.5 fill-current" />
                      )}
                      Stop
                    </button>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
