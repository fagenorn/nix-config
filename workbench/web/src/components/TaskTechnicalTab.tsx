import type { RefObject } from "react";
import { ChevronDown, ChevronRight, GitBranch, Loader2, Terminal } from "lucide-react";
import type { Message, Task, ToolEvent } from "../types";
import {
  formatTokens,
  formatToolDuration,
  formatUsd,
  isFiniteNumber,
  summarizeToolParameters,
} from "./formatters";
import { timeAgo } from "./StatusBadge";

interface Props {
  task: Task;
  isActive: boolean;
  liveText: string;
  systemMessages: Message[];
  allTools: ToolEvent[];
  expandedTools: Record<number, boolean>;
  onToggleTool: (absIdx: number) => void;
  bottomRef: RefObject<HTMLDivElement | null>;
}

export function TaskTechnicalTab({
  task,
  isActive,
  liveText,
  systemMessages,
  allTools,
  expandedTools,
  onToggleTool,
  bottomRef,
}: Props) {
  const totalTokens =
    (isFiniteNumber(task.input_tokens) ? task.input_tokens : 0) +
    (isFiniteNumber(task.output_tokens) ? task.output_tokens : 0);
  const costLabel = formatUsd(task.cost_usd, { hideZero: true });

  return (
    <div className="space-y-4">
      {/* Developer Metadata Bar */}
      <div className="rounded-xl border border-zinc-800 bg-[#111114] p-3.5 flex flex-wrap items-center gap-x-4 gap-y-1.5 text-xs text-zinc-400 font-mono">
        <span>Started by: {task.created_by || "owner"}</span>
        <span>
          Backend: {task.backend}
          {task.model ? `/${task.model}` : ""}
        </span>
        {task.branch && (
          <span className="inline-flex items-center gap-1">
            <GitBranch className="w-3 h-3" /> {task.branch}
          </span>
        )}
        {task.head_commit && <span>HEAD: {task.head_commit.slice(0, 8)}</span>}
        {totalTokens > 0 && (
          <span>
            {formatTokens(totalTokens)} tokens
            {costLabel ? ` · ${costLabel}` : ""}
          </span>
        )}
      </div>

      {/* Raw Live Streaming Text */}
      {isActive && (
        <div className="rounded-xl border border-zinc-800 bg-[#0b0b0e] px-4 py-3 text-xs font-mono text-zinc-300 whitespace-pre-wrap">
          <div className="flex items-center gap-2 text-zinc-400 mb-2 font-sans font-medium">
            <Loader2 className="w-3.5 h-3.5 animate-spin" />
            Live model output
          </div>
          {liveText || <span className="text-zinc-500 italic">Waiting for next token or tool output…</span>}
        </div>
      )}

      {/* System / Harness Event Log */}
      {systemMessages.length > 0 && (
        <div className="space-y-1.5">
          <div className="text-[11px] uppercase tracking-wider text-zinc-500 font-semibold">
            System & Verification Log ({systemMessages.length})
          </div>
          {systemMessages.map((m) => (
            <div
              key={m.id}
              className="rounded-lg border border-zinc-800/70 bg-zinc-950/70 px-3 py-2 text-xs font-mono text-zinc-400 whitespace-pre-wrap"
            >
              <span className="text-zinc-600 mr-2">[{timeAgo(m.created_at)}]</span>
              {m.content}
            </div>
          ))}
        </div>
      )}

      {/* Tool Execution Trail */}
      {allTools.length > 0 ? (
        <div className="space-y-1.5">
          <div className="text-[11px] uppercase tracking-wider text-zinc-500 font-semibold">
            Tool Activity ({allTools.length})
          </div>
          {allTools.slice(-60).map((t, idx) => {
            const absIdx = Math.max(0, allTools.length - 60) + idx;
            const open = Boolean(expandedTools[absIdx]);
            const summary = summarizeToolParameters(t.parameters);
            const durationLabel = formatToolDuration(t.duration_seconds);
            return (
              <div
                key={absIdx}
                className="rounded-lg border border-zinc-800/80 bg-zinc-950/70 text-xs overflow-hidden"
              >
                <button
                  type="button"
                  onClick={() => onToggleTool(absIdx)}
                  className="w-full flex items-center justify-between gap-2 px-3 py-1.5 text-left hover:bg-zinc-900/60"
                >
                  <div className="flex items-center gap-2 min-w-0">
                    {open ? (
                      <ChevronDown className="w-3.5 h-3.5 text-zinc-500 shrink-0" />
                    ) : (
                      <ChevronRight className="w-3.5 h-3.5 text-zinc-500 shrink-0" />
                    )}
                    <Terminal
                      className={`w-3.5 h-3.5 shrink-0 ${
                        t.error ? "text-rose-400" : t.state === "ACTIVE" ? "text-zinc-300 animate-pulse" : "text-emerald-400"
                      }`}
                    />
                    <span className="font-mono text-zinc-200 font-medium">{t.name}</span>
                    <span className="font-mono text-zinc-500 truncate">{summary}</span>
                  </div>
                  {durationLabel && (
                    <span className="font-mono text-[11px] text-zinc-500 shrink-0">{durationLabel}</span>
                  )}
                </button>
                {open && (
                  <div className="border-t border-zinc-800/80 p-3 space-y-2 bg-black/40 font-mono text-[11px]">
                    <pre className="text-zinc-400 overflow-x-auto whitespace-pre-wrap">
                      {JSON.stringify(t.parameters ?? {}, null, 2)}
                    </pre>
                    {t.output && (
                      <pre className="text-zinc-200 overflow-x-auto whitespace-pre-wrap border-t border-zinc-800 pt-2 max-h-72">
                        {t.output}
                      </pre>
                    )}
                    {t.error && (
                      <pre className="text-rose-300 overflow-x-auto whitespace-pre-wrap border-t border-rose-500/30 pt-2">
                        {JSON.stringify(t.error, null, 2)}
                      </pre>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      ) : (
        <div className="rounded-xl border border-zinc-800 bg-zinc-950/50 p-8 text-center text-xs text-zinc-500">
          No tool activity recorded yet.
        </div>
      )}
      <div ref={bottomRef} />
    </div>
  );
}
