import { Archive, ArchiveRestore, ChevronDown, ChevronRight, Clock, Loader2 } from "lucide-react";
import { ACTIVE_STATUSES, ARCHIVABLE_STATUSES, StatusBadge, StatusDot, timeAgo } from "./StatusBadge";
import { StarterBadge } from "./StarterBadge";
import { formatWaitingOn, getUnmetPrerequisites, humanizeDiffSummary } from "./humanize";
import type { Task } from "../types";

export interface TaskRowGroup {
  task: Task;
  children: Task[];
  allChildren: Task[];
}

interface Props {
  group: TaskRowGroup;
  taskById: Map<string, Task>;
  currentActor: string;
  muted?: boolean;
  showProjectBadge: boolean;
  isCollapsed: boolean;
  isBusyArchive: boolean;
  onToggleCollapse: (missionId: string) => void;
  onToggleArchive: (task: Task) => void;
  onOpenTask: (taskId: string) => void;
}

export function TaskRowItem({
  group: { task: t, children, allChildren },
  taskById,
  currentActor,
  muted,
  showProjectBadge,
  isCollapsed,
  isBusyArchive,
  onToggleCollapse,
  onToggleArchive,
  onOpenTask,
}: Props) {
  const isMission = allChildren.length > 0;
  const readyKids = allChildren.filter((w) => w.status === "ready" || w.status === "shipped").length;
  const activeKids = allChildren.filter((w) => ACTIVE_STATUSES.includes(w.status)).length;
  const donePct = isMission ? Math.round((readyKids / allChildren.length) * 100) : 0;
  const activePct = isMission ? Math.round((activeKids / allChildren.length) * 100) : 0;
  const isArchived = Boolean(t.archived);
  const canArchiveToggle = ARCHIVABLE_STATUSES.includes(t.status) || isArchived;
  const waitingLabel =
    t.status === "queued" ? formatWaitingOn(getUnmetPrerequisites(t, taskById)) : "";

  return (
    <div className={isMission ? "bg-[#111116]/60" : ""}>
      <div
        className={`flex items-center justify-between gap-3 px-4 py-3 hover:bg-zinc-900/70 transition group ${
          muted ? "opacity-80 hover:opacity-100" : ""
        }`}
      >
        <div className="flex items-center gap-2.5 min-w-0 flex-1">
          {isMission ? (
            <button
              onClick={(e) => {
                e.stopPropagation();
                onToggleCollapse(t.id);
              }}
              className="rounded p-0.5 text-zinc-500 hover:text-zinc-200 hover:bg-zinc-800 shrink-0"
              title={isCollapsed ? "Expand parallel tracks" : "Collapse parallel tracks"}
            >
              {isCollapsed ? (
                <ChevronRight className="w-3.5 h-3.5" />
              ) : (
                <ChevronDown className="w-3.5 h-3.5" />
              )}
            </button>
          ) : (
            <StatusDot status={t.status} />
          )}

          <button onClick={() => onOpenTask(t.id)} className="min-w-0 flex-1 text-left">
            <div className="flex items-center gap-2 flex-wrap">
              {isMission && (
                <span className="inline-flex items-center rounded border border-zinc-700/80 bg-zinc-900 px-1.5 py-0.5 text-[10px] font-medium text-zinc-300 shrink-0">
                  Parallel
                </span>
              )}
              <span className="text-sm font-medium text-zinc-100 truncate group-hover:text-white">
                {t.title}
              </span>
              {showProjectBadge && (
                <span className="rounded bg-zinc-800/90 px-1.5 py-0.5 text-[10px] text-zinc-400 shrink-0">
                  {t.project_name}
                </span>
              )}
              {isArchived && (
                <span className="rounded border border-zinc-800 bg-zinc-950 px-1.5 py-0.5 text-[10px] text-zinc-500 shrink-0">
                  Archived
                </span>
              )}
            </div>

            <div className="flex items-center gap-x-2.5 gap-y-1 mt-0.5 text-[11px] text-zinc-500 flex-wrap">
              <StarterBadge createdBy={t.created_by} currentActor={currentActor} variant="inline" />
              {isMission ? (
                <>
                  <span className="font-mono text-zinc-400 tabular-nums">
                    <span className="text-zinc-200">{readyKids}</span>/{allChildren.length} complete
                  </span>
                  <div className="w-20 h-1 rounded-full bg-zinc-800 overflow-hidden flex">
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
                </>
              ) : null}
              {waitingLabel && (
                <span className="inline-flex items-center gap-1 text-zinc-400 truncate max-w-[260px]" title={waitingLabel}>
                  <Clock className="w-3 h-3 text-zinc-500 shrink-0" />
                  <span className="truncate">{waitingLabel}</span>
                </span>
              )}
              {t.diff_summary && !isMission && (
                <span className="text-zinc-400">{humanizeDiffSummary(t.diff_summary)}</span>
              )}
              {t.error && (
                <span className="text-rose-400 truncate max-w-[260px]">{t.error}</span>
              )}
              <span>{timeAgo(t.finished_at || t.updated_at)}</span>
            </div>
          </button>
        </div>

        <div className="flex items-center gap-2 shrink-0">
          {canArchiveToggle && (
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                onToggleArchive(t);
              }}
              disabled={isBusyArchive}
              className={`inline-flex items-center justify-center rounded-md border border-zinc-800 bg-zinc-950/80 p-1.5 text-zinc-400 hover:text-zinc-100 hover:border-zinc-700 disabled:opacity-50 transition ${
                isBusyArchive
                  ? "opacity-100"
                  : "opacity-0 group-hover:opacity-100 focus:opacity-100"
              }`}
              title={isArchived ? "Restore to activity" : "Archive"}
              aria-label={isArchived ? `Restore ${t.title}` : `Archive ${t.title}`}
            >
              {isBusyArchive ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : isArchived ? (
                <ArchiveRestore className="w-3.5 h-3.5" />
              ) : (
                <Archive className="w-3.5 h-3.5" />
              )}
            </button>
          )}
          <button onClick={() => onOpenTask(t.id)} className="flex items-center gap-2 shrink-0">
            <StatusBadge status={t.status} compact />
            <ChevronRight className="w-4 h-4 text-zinc-600 group-hover:text-zinc-400" />
          </button>
        </div>
      </div>

      {/* Nested Parallel Tracks */}
      {isMission && !isCollapsed && children.length > 0 && (
        <div className="pl-6 pr-3 pb-2.5 space-y-1">
          <div className="border-l border-zinc-800 pl-3 space-y-1">
            {children.map((w) => {
              const wWaiting =
                w.status === "queued" ? formatWaitingOn(getUnmetPrerequisites(w, taskById)) : "";
              return (
                <button
                  key={w.id}
                  onClick={() => onOpenTask(w.id)}
                  className="w-full flex items-center justify-between gap-3 rounded-lg px-3 py-2 text-left bg-zinc-950/60 hover:bg-zinc-900/90 border border-zinc-800/60 hover:border-zinc-700 transition group"
                >
                  <div className="flex items-center gap-2.5 min-w-0">
                    <StatusDot status={w.status} />
                    <div className="min-w-0">
                      <div className="text-xs font-medium text-zinc-200 truncate group-hover:text-white">
                        {w.title}
                      </div>
                      <div className="flex items-center gap-2 mt-0.5 text-[10px] text-zinc-500 flex-wrap">
                        {(w.created_by || "") !== (t.created_by || "") && (
                          <StarterBadge
                            createdBy={w.created_by}
                            currentActor={currentActor}
                            variant="inline"
                          />
                        )}
                        {wWaiting && (
                          <span className="inline-flex items-center gap-1 text-zinc-400 truncate max-w-[240px]" title={wWaiting}>
                            <Clock className="w-2.5 h-2.5 text-zinc-500 shrink-0" />
                            <span className="truncate">{wWaiting}</span>
                          </span>
                        )}
                        {w.diff_summary && (
                          <span className="text-zinc-400">{humanizeDiffSummary(w.diff_summary)}</span>
                        )}
                        {w.error && (
                          <span className="text-rose-400 truncate max-w-[220px]">{w.error}</span>
                        )}
                        <span>{timeAgo(w.updated_at)}</span>
                      </div>
                    </div>
                  </div>
                  <div className="flex items-center gap-1.5 shrink-0">
                    <StatusBadge status={w.status} compact />
                    <ChevronRight className="w-3.5 h-3.5 text-zinc-600 group-hover:text-zinc-400" />
                  </div>
                </button>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
