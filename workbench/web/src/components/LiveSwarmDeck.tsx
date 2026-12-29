import { useEffect, useState } from "react";
import { ArrowUpRight, Clock, Loader2, Square } from "lucide-react";
import type { Task, ToolEvent } from "../types";
import { ACTIVE_STATUSES, StatusDot } from "./StatusBadge";
import { StarterBadge } from "./StarterBadge";
import { formatWaitingOn, getUnmetPrerequisites, humanizePhase, humanizeTool } from "./humanize";

interface ActiveMissionGroup {
  mission: Task;
  workers: Task[];
}

interface Props {
  activeAgents: Task[];
  activeMissions: ActiveMissionGroup[];
  taskById: Map<string, Task>;
  currentActor: string;
  showProjectBadge: boolean;
  liveToolsByTask: Record<string, ToolEvent[]>;
  lastToolByTask: Record<string, ToolEvent>;
  onInspect: (taskId: string) => void;
  onStop: (taskId: string) => Promise<void>;
}

function formatElapsed(iso?: string, nowMs?: number): string {
  if (!iso) return "";
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return "";
  const sec = Math.max(0, Math.floor(((nowMs ?? Date.now()) - ts) / 1000));
  if (sec < 60) return `${sec}s`;
  const min = Math.floor(sec / 60);
  if (min < 60) return `${min}m`;
  const hr = Math.floor(min / 60);
  const remMin = min % 60;
  return remMin > 0 ? `${hr}h ${remMin}m` : `${hr}h`;
}

export function LiveSwarmDeck({
  activeAgents,
  activeMissions,
  taskById,
  currentActor,
  showProjectBadge,
  liveToolsByTask,
  lastToolByTask,
  onInspect,
  onStop,
}: Props) {
  const [stoppingIds, setStoppingIds] = useState<Record<string, boolean>>({});
  const [deckError, setDeckError] = useState("");
  const [nowMs, setNowMs] = useState(() => Date.now());

  useEffect(() => {
    if (activeAgents.length === 0) return;
    const timer = setInterval(() => setNowMs(Date.now()), 10_000);
    return () => clearInterval(timer);
  }, [activeAgents.length]);

  if (activeAgents.length === 0 && activeMissions.length === 0) return null;

  async function handleStop(taskId: string) {
    setStoppingIds((p) => ({ ...p, [taskId]: true }));
    setDeckError("");
    try {
      await onStop(taskId);
    } catch (e: unknown) {
      setDeckError(e instanceof Error ? e.message : "Failed to stop agent");
    } finally {
      setStoppingIds((p) => {
        const next = { ...p };
        delete next[taskId];
        return next;
      });
    }
  }

  return (
    <section className="space-y-2">
      {/* Quiet Section Header */}
      <div className="flex items-center gap-2">
        <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse" />
        <h2 className="text-xs font-medium text-zinc-300">In progress</h2>
        <span className="text-xs text-zinc-500 tabular-nums">{activeAgents.length} active</span>
      </div>

      {deckError && (
        <div className="rounded-lg border border-rose-500/35 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
          {deckError}
        </div>
      )}

      {/* Parallel Parent Compact 1-Line Progress Strips */}
      {activeMissions.length > 0 && (
        <div className="rounded-xl border border-zinc-800/90 bg-[#111114] divide-y divide-zinc-800/70 overflow-hidden">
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
                onClick={() => onInspect(mission.id)}
                role="button"
                tabIndex={0}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    onInspect(mission.id);
                  }
                }}
                className="flex items-center justify-between gap-3 px-3.5 min-h-[40px] py-2 hover:bg-zinc-900/60 transition cursor-pointer group"
              >
                <div className="flex items-center gap-2 min-w-0 flex-1">
                  <span className="rounded border border-zinc-800 bg-zinc-900 px-1.5 py-0.5 text-[10px] font-medium text-zinc-400 shrink-0">
                    Parallel
                  </span>
                  <span className="text-[13px] font-medium text-zinc-100 group-hover:text-white truncate">
                    {mission.title}
                  </span>
                  {showProjectBadge && mission.project_name && (
                    <span className="rounded bg-zinc-800/80 px-1.5 py-0.5 text-[10px] text-zinc-400 shrink-0 hidden sm:inline">
                      {mission.project_name}
                    </span>
                  )}
                </div>

                <div className="flex items-center gap-2.5 sm:gap-3 shrink-0">
                  <StarterBadge
                    createdBy={mission.created_by}
                    currentActor={currentActor}
                    variant="compact"
                  />
                  <div className="w-20 h-1 rounded-full bg-zinc-900 overflow-hidden flex">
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
                  <span className="text-[11px] text-zinc-400 tabular-nums whitespace-nowrap">
                    {readyCount}/{total} complete
                    {failedCount > 0 && <span className="text-rose-400 ml-1">· {failedCount} failed</span>}
                  </span>
                  <ArrowUpRight className="w-3.5 h-3.5 text-zinc-600 group-hover:text-zinc-300 transition" />
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Compact Single-Row-Per-Task Active Panel (~44px per row) */}
      {activeAgents.length > 0 && (
        <div className="rounded-xl border border-zinc-800/90 bg-[#111114] divide-y divide-zinc-800/70 overflow-hidden">
          {activeAgents.map((t) => {
            const parent = t.parent_task_id ? taskById.get(t.parent_task_id) : undefined;
            const activeTools = liveToolsByTask[t.id] || [];
            const latestTool = activeTools[activeTools.length - 1] || lastToolByTask[t.id];
            const waitingLabel =
              t.status === "queued" ? formatWaitingOn(getUnmetPrerequisites(t, taskById)) : "";
            const activityLine = waitingLabel || (latestTool ? humanizeTool(latestTool) : humanizePhase(t.status));
            const isStopping = Boolean(stoppingIds[t.id]);
            const elapsed = t.status !== "queued" && t.started_at ? formatElapsed(t.started_at, nowMs) : "";

            return (
              <div
                key={t.id}
                onClick={() => onInspect(t.id)}
                role="button"
                tabIndex={0}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    onInspect(t.id);
                  }
                }}
                className="flex items-center justify-between gap-3 px-3.5 min-h-[44px] py-2 hover:bg-zinc-900/60 transition cursor-pointer group"
              >
                <div className="flex items-center gap-2.5 min-w-0 flex-1">
                  <StatusDot status={t.status} />
                  <span className="text-[13px] font-medium text-zinc-100 group-hover:text-white truncate shrink min-w-0 max-w-[42%]">
                    {t.title}
                  </span>
                  {showProjectBadge && t.project_name && (
                    <span className="rounded bg-zinc-800/80 px-1.5 py-0.5 text-[10px] text-zinc-400 shrink-0 hidden sm:inline">
                      {t.project_name}
                    </span>
                  )}
                  {parent && (
                    <span
                      className="text-[11px] text-zinc-500 truncate max-w-[140px] hidden lg:inline shrink-0"
                      title={parent.title}
                    >
                      ↳ {parent.title}
                    </span>
                  )}
                  <span className="text-zinc-700 hidden md:inline shrink-0">·</span>
                  <span className="inline-flex items-center gap-1.5 text-xs text-zinc-400 truncate min-w-0 flex-1">
                    {waitingLabel ? (
                      <Clock className="w-3 h-3 text-zinc-500 shrink-0 hidden md:inline" />
                    ) : (
                      <Loader2 className="w-3 h-3 text-zinc-500 animate-spin shrink-0 hidden md:inline" />
                    )}
                    <span className="truncate">{activityLine}</span>
                  </span>
                </div>

                <div className="flex items-center gap-2 shrink-0">
                  <StarterBadge
                    createdBy={t.created_by}
                    currentActor={currentActor}
                    variant="compact"
                  />
                  {elapsed && (
                    <span className="text-[11px] font-mono text-zinc-500 tabular-nums">
                      {elapsed}
                    </span>
                  )}
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      handleStop(t.id);
                    }}
                    disabled={isStopping}
                    className={`inline-flex items-center justify-center rounded-md border border-zinc-800 bg-zinc-950/80 p-1.5 text-zinc-400 hover:text-rose-300 hover:border-rose-500/35 disabled:opacity-50 transition ${
                      isStopping
                        ? "opacity-100"
                        : "opacity-0 group-hover:opacity-100 focus:opacity-100"
                    }`}
                    title="Stop"
                    aria-label={`Stop ${t.title}`}
                  >
                    {isStopping ? (
                      <Loader2 className="w-3 h-3 animate-spin" />
                    ) : (
                      <Square className="w-2.5 h-2.5 fill-current" />
                    )}
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
