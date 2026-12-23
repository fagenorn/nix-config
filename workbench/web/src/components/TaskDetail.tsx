import { useEffect, useRef, useState } from "react";
import {
  ArrowLeft,
  Check,
  ChevronDown,
  ChevronRight,
  ExternalLink,
  FileCode2,
  GitBranch,
  GitMerge,
  GitPullRequest,
  HelpCircle,
  Loader2,
  MessageSquare,
  RotateCcw,
  Send,
  Sparkles,
  Square,
  Terminal,
  Trash2,
} from "lucide-react";
import { api } from "../api";
import type { DiffInfo, Task, TaskDetailData, ToolEvent } from "../types";
import { ACTIVE_STATUSES, formatTokens, StatusBadge, StatusDot, timeAgo } from "./StatusBadge";

interface Props {
  taskId: string;
  allTasks: Task[];
  liveText: string;
  liveTools: ToolEvent[];
  refreshTick: number;
  onBack: () => void;
  onSelectTask: (taskId: string) => void;
  onDeleted: () => void;
}

export function TaskDetail({
  taskId,
  allTasks,
  liveText,
  liveTools,
  refreshTick,
  onBack,
  onSelectTask,
  onDeleted,
}: Props) {
  const [detail, setDetail] = useState<TaskDetailData | null>(null);
  const [diff, setDiff] = useState<DiffInfo | null>(null);
  const [tab, setTab] = useState<"activity" | "diff" | "plan">("activity");
  const [reply, setReply] = useState("");
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<string>("");
  const [actionError, setActionError] = useState("");
  const [expandedTools, setExpandedTools] = useState<Record<number, boolean>>({});
  const bottomRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let cancelled = false;
    api.getTask(taskId).then((d) => {
      if (!cancelled) setDetail(d);
    }).catch(() => {});
    api.getDiff(taskId).then((df) => {
      if (!cancelled) setDiff(df);
    }).catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [taskId, refreshTick]);

  useEffect(() => {
    if (tab === "activity" && liveText) {
      bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
    }
  }, [liveText, liveTools.length, tab]);

  if (!detail) {
    return (
      <div className="flex-1 flex items-center justify-center text-zinc-500 text-sm">
        <Loader2 className="w-4 h-4 animate-spin mr-2" /> Loading task...
      </div>
    );
  }

  const { task, messages, questions, attachments, events } = detail;
  const isActive = ACTIVE_STATUSES.includes(task.status);
  const parentMission = task.parent_task_id
    ? allTasks.find((t) => t.id === task.parent_task_id) || null
    : null;
  const childWorkers = allTasks.filter((t) => t.parent_task_id === task.id);
  const openQuestions = questions.filter((q) => !q.answer);
  const persistedTools: ToolEvent[] = events
    .filter((e) => e.kind === "stream.tool")
    .map((e) => e.payload as unknown as ToolEvent);
  const allTools = [...persistedTools, ...liveTools];

  async function runAction(name: string, fn: () => Promise<unknown>) {
    setBusy(name);
    setActionError("");
    try {
      await fn();
      const [d, df] = await Promise.all([api.getTask(taskId), api.getDiff(taskId)]);
      setDetail(d);
      setDiff(df);
    } catch (e: unknown) {
      setActionError(e instanceof Error ? e.message : "Action failed");
    } finally {
      setBusy("");
    }
  }

  async function submitAllAnswers() {
    const payload: Record<string, string> = {};
    for (const q of openQuestions) {
      const val = (answers[q.id] || q.recommended || "").trim();
      if (val) payload[q.id] = val;
    }
    if (!Object.keys(payload).length) return;
    await runAction("answer", () => api.answerQuestions(taskId, payload));
    setAnswers({});
  }

  async function sendSteering() {
    if (!reply.trim()) return;
    const text = reply.trim();
    setReply("");
    await runAction("message", () => api.sendMessage(taskId, text));
  }

  return (
    <div className="flex flex-col h-full min-h-0">
      {/* Header */}
      <div className="border-b border-zinc-800/90 px-4 sm:px-6 py-3.5 bg-[#0c0c0f]">
        <div className="flex items-start justify-between gap-3 flex-wrap">
          <div className="flex items-start gap-2.5 min-w-0">
            <button
              onClick={onBack}
              className="mt-0.5 rounded-lg p-1.5 text-zinc-400 hover:text-zinc-100 hover:bg-zinc-800/80 transition"
              title="Back"
            >
              <ArrowLeft className="w-4 h-4" />
            </button>
            <div className="min-w-0">
              <div className="flex items-center gap-2 flex-wrap">
                {parentMission && (
                  <button
                    onClick={() => onSelectTask(parentMission.id)}
                    className="inline-flex items-center gap-1 rounded-md border border-zinc-800 bg-zinc-900 px-2 py-0.5 text-[11px] text-zinc-300 hover:border-zinc-700 hover:text-zinc-100 transition"
                    title="Jump to parent task"
                  >
                    ↳ {parentMission.title}
                  </button>
                )}
                <h1 className="text-base font-semibold text-zinc-100 truncate">{task.title}</h1>
                <StatusBadge status={task.status} />
              </div>
              <div className="flex items-center gap-3 mt-1 text-xs text-zinc-500 flex-wrap">
                <span className="text-zinc-300 font-medium">{task.project_name}</span>
                <span>{task.backend}{task.model ? ` / ${task.model}` : ""}</span>
                {task.branch && (
                  <span className="inline-flex items-center gap-1 font-mono text-[11px] text-zinc-400">
                    <GitBranch className="w-3 h-3" /> {task.branch}
                  </span>
                )}
                {(task.input_tokens > 0 || task.output_tokens > 0) && (
                  <span className="font-mono text-[11px]">
                    {formatTokens(task.input_tokens + task.output_tokens)} tok
                    {task.cost_usd > 0 ? ` · $${task.cost_usd.toFixed(2)}` : ""}
                  </span>
                )}
                <span>{timeAgo(task.updated_at)}</span>
              </div>
            </div>
          </div>

          {/* Actions */}
          <div className="flex items-center gap-1.5 flex-wrap">
            {isActive && (
              <button
                onClick={() => runAction("stop", () => api.stopTask(taskId))}
                disabled={busy === "stop"}
                className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-1.5 text-xs font-medium text-rose-300 hover:bg-rose-500/20"
              >
                <Square className="w-3 h-3 fill-current" /> Stop
              </button>
            )}
            {task.status === "awaiting_approval" && (
              <button
                onClick={() => runAction("approve", () => api.approvePlan(taskId))}
                disabled={busy === "approve"}
                className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-500 px-3 py-1.5 text-xs font-semibold text-zinc-950 hover:bg-emerald-400"
              >
                <Check className="w-3.5 h-3.5" /> Approve & Build
              </button>
            )}
            {task.worktree_path && !isActive && task.status !== "shipped" && (
              <>
                <button
                  onClick={() => runAction("ship", () => api.shipTask(taskId, { push: true, run_deploy: true }))}
                  disabled={busy === "ship"}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-500 px-3 py-1.5 text-xs font-semibold text-zinc-950 hover:bg-emerald-400 disabled:opacity-50"
                >
                  {busy === "ship" ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <GitMerge className="w-3.5 h-3.5" />}
                  Ship (Merge & Push)
                </button>
                <button
                  onClick={() => runAction("pr", () => api.createPr(taskId))}
                  disabled={busy === "pr"}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-2.5 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-800"
                >
                  {busy === "pr" ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <GitPullRequest className="w-3.5 h-3.5" />}
                  PR
                </button>
              </>
            )}
            {task.pr_url && (
              <a
                href={task.pr_url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 rounded-lg border border-zinc-700 bg-zinc-900 px-2.5 py-1.5 text-xs text-sky-300 hover:bg-zinc-800"
              >
                Open PR <ExternalLink className="w-3 h-3" />
              </a>
            )}
            {!isActive && (task.status === "failed" || task.status === "stopped") && (
              <button
                onClick={() => runAction("retry", () => api.retryTask(taskId, true))}
                disabled={busy === "retry"}
                className="inline-flex items-center gap-1 rounded-lg border border-zinc-700 bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-200 hover:bg-zinc-800"
              >
                <RotateCcw className="w-3.5 h-3.5" /> Retry
              </button>
            )}
            <button
              onClick={async () => {
                if (!confirm("Delete this task and remove its worktree?")) return;
                await api.deleteTask(taskId);
                onDeleted();
              }}
              className="rounded-lg p-1.5 text-zinc-500 hover:text-rose-400 hover:bg-zinc-900"
              title="Delete task"
            >
              <Trash2 className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>

        {(task.error || actionError) && (
          <div className="mt-2.5 rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-200 font-mono whitespace-pre-wrap">
            {actionError || task.error}
          </div>
        )}

        {/* Sub-tabs */}
        <div className="flex items-center gap-1 mt-3 -mb-3.5">
          <button
            onClick={() => setTab("activity")}
            className={`inline-flex items-center gap-1.5 px-3 py-2 text-xs font-medium border-b-2 transition ${
              tab === "activity"
                ? "border-zinc-100 text-zinc-100"
                : "border-transparent text-zinc-500 hover:text-zinc-300"
            }`}
          >
            <MessageSquare className="w-3.5 h-3.5" />
            Conversation & Live Stream
          </button>
          <button
            onClick={() => setTab("diff")}
            className={`inline-flex items-center gap-1.5 px-3 py-2 text-xs font-medium border-b-2 transition ${
              tab === "diff"
                ? "border-zinc-100 text-zinc-100"
                : "border-transparent text-zinc-500 hover:text-zinc-300"
            }`}
          >
            <FileCode2 className="w-3.5 h-3.5" />
            Diff
            {diff && diff.files.length > 0 && (
              <span className="ml-1 font-mono text-[11px] text-emerald-400">
                +{diff.additions} <span className="text-rose-400">-{diff.deletions}</span>
              </span>
            )}
          </button>
          {task.plan_text && (
            <button
              onClick={() => setTab("plan")}
              className={`inline-flex items-center gap-1.5 px-3 py-2 text-xs font-medium border-b-2 transition ${
                tab === "plan"
                  ? "border-zinc-100 text-zinc-100"
                  : "border-transparent text-zinc-500 hover:text-zinc-300"
              }`}
            >
              <Sparkles className="w-3.5 h-3.5" />
              Plan
            </button>
          )}
        </div>
      </div>

      {/* Body */}
      <div className="flex-1 overflow-y-auto px-4 sm:px-6 py-5 space-y-4">
        {tab === "activity" && (
          <>
            {/* Parallel Child Tracks Panel */}
            {childWorkers.length > 0 && (() => {
              const readyCount = childWorkers.filter((w) => w.status === "ready" || w.status === "shipped").length;
              const activeCount = childWorkers.filter((w) => ACTIVE_STATUSES.includes(w.status)).length;
              const donePct = Math.round((readyCount / childWorkers.length) * 100);
              const activePct = Math.round((activeCount / childWorkers.length) * 100);
              return (
                <div className="rounded-xl border border-zinc-800 bg-[#111114] p-4 space-y-3">
                  <div className="flex items-center justify-between gap-2 flex-wrap">
                    <div className="text-xs font-medium text-zinc-200">
                      Parallel tracks ({childWorkers.length})
                    </div>
                    <span className="text-xs font-mono text-zinc-400 tabular-nums">
                      <span className="text-zinc-100">{readyCount}</span>/{childWorkers.length} complete
                    </span>
                  </div>
                  <div className="h-1 w-full rounded-full bg-zinc-900 overflow-hidden flex">
                    {donePct > 0 && (
                      <div className="h-full bg-emerald-400/90 transition-all duration-500" style={{ width: `${donePct}%` }} />
                    )}
                    {activePct > 0 && (
                      <div
                        className="h-full bg-zinc-400/50 transition-all duration-500"
                        style={{ width: `${Math.min(100 - donePct, activePct)}%` }}
                      />
                    )}
                  </div>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                    {childWorkers.map((w) => (
                      <button
                        key={w.id}
                        onClick={() => onSelectTask(w.id)}
                        className="flex items-center justify-between gap-2 rounded-lg border border-zinc-800/80 bg-[#0b0b0e] px-3 py-2 text-left hover:border-zinc-700 hover:bg-zinc-900/70 transition"
                      >
                        <div className="flex items-center gap-2 min-w-0">
                          <StatusDot status={w.status} />
                          <div className="min-w-0">
                            <div className="text-xs font-medium text-zinc-100 truncate">{w.title}</div>
                            <div className="text-[10px] font-mono text-zinc-500 truncate">
                              {w.backend}{w.model ? `/${w.model}` : ""}
                              {w.diff_summary ? ` · ${w.diff_summary}` : ""}
                            </div>
                          </div>
                        </div>
                        <StatusBadge status={w.status} compact />
                      </button>
                    ))}
                  </div>
                </div>
              );
            })()}

            {/* Open Questions Banner */}
            {openQuestions.length > 0 && (
              <div className="rounded-xl border border-amber-500/40 bg-amber-500/5 p-4 space-y-4">
                <div className="flex items-center gap-2 text-amber-300 text-sm font-semibold">
                  <HelpCircle className="w-4 h-4" />
                  Quick clarification needed ({openQuestions.length})
                </div>
                {openQuestions.map((q) => {
                  const current = answers[q.id] ?? "";
                  return (
                    <div key={q.id} className="space-y-2">
                      <p className="text-sm text-zinc-100 font-medium">{q.prompt}</p>
                      {q.options.length > 0 && (
                        <div className="flex flex-wrap gap-1.5">
                          {q.options.map((opt) => {
                            const selected = (current || q.recommended) === opt;
                            return (
                              <button
                                key={opt}
                                type="button"
                                onClick={() => setAnswers((p) => ({ ...p, [q.id]: opt }))}
                                className={`rounded-lg border px-2.5 py-1 text-xs transition ${
                                  selected
                                    ? "border-amber-400 bg-amber-400/20 text-amber-100 font-medium"
                                    : "border-zinc-700 bg-zinc-900 text-zinc-300 hover:border-zinc-500"
                                }`}
                              >
                                {opt}
                                {opt === q.recommended ? " (Recommended)" : ""}
                              </button>
                            );
                          })}
                        </div>
                      )}
                      <input
                        type="text"
                        value={current}
                        onChange={(e) => setAnswers((p) => ({ ...p, [q.id]: e.target.value }))}
                        onKeyDown={(e) => {
                          if (e.key === "Enter") submitAllAnswers();
                        }}
                        placeholder={
                          q.recommended
                            ? `Custom answer (or leave blank to use "${q.recommended}")`
                            : "Type your answer..."
                        }
                        className="w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-1.5 text-xs text-zinc-100 placeholder-zinc-500 focus:outline-none focus:border-amber-400"
                      />
                    </div>
                  );
                })}
                <button
                  onClick={submitAllAnswers}
                  disabled={busy === "answer"}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-amber-400 px-3.5 py-1.5 text-xs font-semibold text-zinc-950 hover:bg-amber-300"
                >
                  {busy === "answer" ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Send className="w-3.5 h-3.5" />}
                  Submit Answers & Continue
                </button>
              </div>
            )}

            {/* Attachments */}
            {attachments.length > 0 && (
              <div className="flex flex-wrap gap-2">
                {attachments.map((att) =>
                  att.mime.startsWith("image/") ? (
                    <a key={att.id} href={`/api/attachments/${att.id}`} target="_blank" rel="noreferrer">
                      <img
                        src={`/api/attachments/${att.id}`}
                        alt={att.filename}
                        className="h-24 rounded-lg border border-zinc-800 object-cover hover:border-zinc-600"
                      />
                    </a>
                  ) : (
                    <a
                      key={att.id}
                      href={`/api/attachments/${att.id}`}
                      target="_blank"
                      rel="noreferrer"
                      className="rounded-lg border border-zinc-800 bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-300 hover:border-zinc-600"
                    >
                      {att.filename}
                    </a>
                  )
                )}
              </div>
            )}

            {/* Messages */}
            <div className="space-y-3">
              {messages.map((m) => (
                <div
                  key={m.id}
                  className={`rounded-xl px-4 py-3 text-sm leading-relaxed whitespace-pre-wrap ${
                    m.role === "user"
                      ? "bg-zinc-900/90 border border-zinc-800 text-zinc-100"
                      : m.role === "system"
                      ? "bg-zinc-950/60 border border-zinc-800/60 text-zinc-400 text-xs font-mono"
                      : "bg-[#111116] border border-zinc-800/80 text-zinc-200"
                  }`}
                >
                  <div className="flex items-center justify-between text-[11px] text-zinc-500 mb-1.5 font-sans">
                    <span className="font-medium text-zinc-400">
                      {m.role === "user" ? m.author || "You" : m.role === "system" ? "System" : `Agent (${task.backend})`}
                    </span>
                    <span>{timeAgo(m.created_at)}</span>
                  </div>
                  {m.content}
                </div>
              ))}
            </div>

            {/* Tool execution trail */}
            {allTools.length > 0 && (
              <div className="space-y-1.5">
                <div className="text-[11px] uppercase tracking-wider text-zinc-500 font-semibold">
                  Tool Activity ({allTools.length})
                </div>
                {allTools.slice(-40).map((t, idx) => {
                  const open = Boolean(expandedTools[idx]);
                  const summary =
                    (t.parameters?.CommandLine as string) ||
                    (t.parameters?.command as string) ||
                    (t.parameters?.Path as string) ||
                    (t.parameters?.file_path as string) ||
                    JSON.stringify(t.parameters || {}).slice(0, 90);
                  return (
                    <div
                      key={idx}
                      className="rounded-lg border border-zinc-800/80 bg-zinc-950/70 text-xs overflow-hidden"
                    >
                      <button
                        type="button"
                        onClick={() => setExpandedTools((p) => ({ ...p, [idx]: !open }))}
                        className="w-full flex items-center justify-between gap-2 px-3 py-1.5 text-left hover:bg-zinc-900/60"
                      >
                        <div className="flex items-center gap-2 min-w-0">
                          {open ? <ChevronDown className="w-3.5 h-3.5 text-zinc-500 shrink-0" /> : <ChevronRight className="w-3.5 h-3.5 text-zinc-500 shrink-0" />}
                          <Terminal className={`w-3.5 h-3.5 shrink-0 ${t.error ? "text-rose-400" : t.state === "ACTIVE" ? "text-sky-400 animate-pulse" : "text-emerald-400"}`} />
                          <span className="font-mono text-zinc-200 font-medium">{t.name}</span>
                          <span className="font-mono text-zinc-500 truncate">{summary}</span>
                        </div>
                        {t.duration_seconds !== undefined && (
                          <span className="font-mono text-[11px] text-zinc-500 shrink-0">{t.duration_seconds.toFixed(1)}s</span>
                        )}
                      </button>
                      {open && (
                        <div className="border-t border-zinc-800/80 p-3 space-y-2 bg-black/40 font-mono text-[11px]">
                          <pre className="text-zinc-400 overflow-x-auto whitespace-pre-wrap">
                            {JSON.stringify(t.parameters, null, 2)}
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
            )}

            {/* Live streaming text */}
            {isActive && (
              <div className="rounded-xl border border-sky-500/30 bg-sky-500/5 px-4 py-3 text-sm text-zinc-200 whitespace-pre-wrap">
                <div className="flex items-center gap-2 text-xs text-sky-300 mb-1.5 font-medium">
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  {task.status === "swarming"
                    ? "Running parallel tracks..."
                    : task.status === "triaging"
                    ? "Triaging request..."
                    : task.status === "verifying"
                    ? "Running verification checks..."
                    : task.status === "watching_ci"
                    ? "Watching GitHub CI — will auto-rebase, self-heal, and merge automatically..."
                    : "Agent working live..."}
                </div>
                {liveText || <span className="text-zinc-500 italic">Waiting for next token or tool output...</span>}
              </div>
            )}
            <div ref={bottomRef} />
          </>
        )}

        {tab === "diff" && (
          <div className="space-y-4">
            {!diff || diff.files.length === 0 ? (
              <div className="rounded-xl border border-zinc-800 bg-zinc-950/50 p-8 text-center text-sm text-zinc-500">
                No file changes recorded yet.
              </div>
            ) : (
              <>
                {diff.commits.length > 0 && (
                  <div className="rounded-xl border border-zinc-800 bg-zinc-950/60 p-3.5 space-y-1.5">
                    <div className="text-[11px] uppercase tracking-wider text-zinc-500 font-semibold">Commits</div>
                    {diff.commits.map((c) => (
                      <div key={c.sha} className="flex items-center justify-between text-xs gap-2">
                        <div className="flex items-center gap-2 min-w-0">
                          <span className="font-mono text-emerald-400">{c.sha}</span>
                          <span className="text-zinc-200 truncate">{c.subject}</span>
                        </div>
                        <span className="text-zinc-500 shrink-0">{c.when}</span>
                      </div>
                    ))}
                  </div>
                )}

                <div className="rounded-xl border border-zinc-800 bg-zinc-950/60 p-3.5 space-y-1">
                  <div className="text-[11px] uppercase tracking-wider text-zinc-500 font-semibold mb-1.5">
                    Changed Files ({diff.files.length})
                  </div>
                  {diff.files.map((f) => (
                    <div key={f.path} className="flex items-center justify-between text-xs font-mono py-0.5">
                      <span className="text-zinc-300 truncate">{f.path}</span>
                      <span className="shrink-0 ml-3">
                        <span className="text-emerald-400">+{f.additions}</span>{" "}
                        <span className="text-rose-400">-{f.deletions}</span>
                      </span>
                    </div>
                  ))}
                </div>

                <div className="rounded-xl border border-zinc-800 bg-[#0b0b0e] overflow-x-auto font-mono text-xs leading-5 p-3">
                  {diff.diff.split("\n").map((line, i) => {
                    let cls = "text-zinc-400";
                    if (line.startsWith("+") && !line.startsWith("+++")) cls = "text-emerald-300 bg-emerald-500/10";
                    else if (line.startsWith("-") && !line.startsWith("---")) cls = "text-rose-300 bg-rose-500/10";
                    else if (line.startsWith("@@")) cls = "text-sky-300 bg-sky-500/10";
                    else if (line.startsWith("diff --git")) cls = "text-zinc-100 font-semibold pt-2 border-t border-zinc-800 mt-2";
                    return (
                      <div key={i} className={`px-2 whitespace-pre ${cls}`}>
                        {line || " "}
                      </div>
                    );
                  })}
                </div>
              </>
            )}
          </div>
        )}

        {tab === "plan" && (
          <div className="rounded-xl border border-zinc-800 bg-[#111114] p-5 text-sm text-zinc-200 whitespace-pre-wrap leading-relaxed">
            {task.plan_text}
          </div>
        )}
      </div>

      {/* Sticky Steer / Follow-up Bar */}
      <div className="border-t border-zinc-800 bg-[#0c0c0f] p-3 px-4 sm:px-6">
        <div className="flex items-center gap-2">
          <input
            type="text"
            value={reply}
            onChange={(e) => setReply(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                sendSteering();
              }
            }}
            placeholder={
              isActive
                ? "Steer or interrupt this running task..."
                : "Ask for a follow-up tweak in this same session & worktree..."
            }
            className="flex-1 rounded-lg border border-zinc-800 bg-zinc-950 px-3.5 py-2 text-sm text-zinc-100 placeholder-zinc-500 focus:outline-none focus:border-zinc-600"
          />
          <button
            onClick={sendSteering}
            disabled={!reply.trim() || busy === "message"}
            className="inline-flex items-center gap-1.5 rounded-lg bg-zinc-100 px-3.5 py-2 text-xs font-semibold text-zinc-950 hover:bg-white disabled:opacity-40"
          >
            {busy === "message" ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Send className="w-3.5 h-3.5" />}
            Send
          </button>
        </div>
      </div>
    </div>
  );
}
