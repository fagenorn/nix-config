import { useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  Archive,
  ArchiveRestore,
  ArrowLeft,
  Check,
  ChevronDown,
  ChevronRight,
  Clock,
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
import { api, ApiError } from "../api";
import {
  applyLiveSegment,
  commitLiveSegment,
  createDictationSession,
  type DictationPhase,
  getDictationInputPresentation,
  type LiveDictationSession,
  revertDictationSession,
} from "../audio/voiceCapture";
import type { DiffInfo, Task, TaskDetailData, ToolEvent } from "../types";
import { DictationButton, type DictationHandle } from "./DictationButton";
import { ProposedPlanCard } from "./ProposedPlanCard";
import { StarterBadge } from "./StarterBadge";
import {
  ACTIVE_STATUSES,
  ARCHIVABLE_STATUSES,
  formatTokens,
  NEEDS_YOU_STATUSES,
  StatusBadge,
  StatusDot,
  timeAgo,
} from "./StatusBadge";
import { formatStarter } from "./starter";
import {
  extractExecutiveSummary,
  extractStructuredPlan,
  formatWaitingOn,
  getProgressSteps,
  getUnmetPrerequisites,
  humanizeDiffSummary,
  humanizePhase,
  humanizeTool,
} from "./humanize";
import { formatDuration } from "./InsightsView";
import { MarkdownView } from "./MarkdownView";

interface Props {
  taskId: string;
  allTasks: Task[];
  currentActor: string;
  liveText: string;
  liveTools: ToolEvent[];
  refreshTick: number;
  onBack: () => void;
  onSelectTask: (taskId: string) => void;
  onDeleted: () => void;
  onNotFound?: () => void;
  onTaskLoaded?: (task: Task) => void;
}

export function TaskDetail({
  taskId,
  allTasks,
  currentActor,
  liveText,
  liveTools,
  refreshTick,
  onBack,
  onSelectTask,
  onDeleted,
  onNotFound,
  onTaskLoaded,
}: Props) {
  const [detail, setDetail] = useState<TaskDetailData | null>(null);
  const [diff, setDiff] = useState<DiffInfo | null>(null);
  const [tab, setTab] = useState<"overview" | "technical" | "diff" | "plan">("overview");
  const [reply, setReply] = useState("");
  const [planTweak, setPlanTweak] = useState("");
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<string>("");
  const actionLockRef = useRef(false);
  const submittingAnswerRef = useRef(false);
  const [actionError, setActionError] = useState("");
  const [expandedTools, setExpandedTools] = useState<Record<number, boolean>>({});
  const [showRequest, setShowRequest] = useState(false);
  const [showFullNotes, setShowFullNotes] = useState(false);
  const [replyVoiceError, setReplyVoiceError] = useState("");
  const [replyDictationPhase, setReplyDictationPhase] = useState<DictationPhase>("idle");
  const bodyScrollRef = useRef<HTMLDivElement>(null);
  const isNearBottomRef = useRef(true);
  const bottomRef = useRef<HTMLDivElement>(null);
  const replyInputRef = useRef<HTMLInputElement>(null);
  const replyDictationRef = useRef<DictationHandle>(null);
  const replySessionRef = useRef<LiveDictationSession | null>(null);
  const questionInputRefs = useRef<Record<string, HTMLInputElement | null>>({});
  const submitAnswersBtnRef = useRef<HTMLButtonElement>(null);
  const replyRef = useRef(reply);
  replyRef.current = reply;
  const replyErrTimerRef = useRef<number | null>(null);

  const activeTaskIdRef = useRef(taskId);
  activeTaskIdRef.current = taskId;
  const detailSeqRef = useRef(0);
  const loadAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    return () => {
      if (replyErrTimerRef.current !== null) window.clearTimeout(replyErrTimerRef.current);
      loadAbortRef.current?.abort();
      loadAbortRef.current = null;
    };
  }, []);

  const onNotFoundRef = useRef(onNotFound);
  const onTaskLoadedRef = useRef(onTaskLoaded);
  onNotFoundRef.current = onNotFound;
  onTaskLoadedRef.current = onTaskLoaded;

  useEffect(() => {
    replyDictationRef.current?.cancel();
    replySessionRef.current = null;
    replyRef.current = "";
    setReply("");
    setPlanTweak("");
    setAnswers({});
    setExpandedTools({});
    setShowRequest(false);
    setShowFullNotes(false);
    setReplyVoiceError("");
    setDetail((prev) => (prev && prev.task.id === taskId ? prev : null));
    setDiff(null);
    setTab("overview");
    setActionError("");
    isNearBottomRef.current = true;
  }, [taskId]);

  useEffect(() => {
    loadAbortRef.current?.abort();
    const ctrl = new AbortController();
    loadAbortRef.current = ctrl;
    const seq = ++detailSeqRef.current;
    const reqTaskId = taskId;

    api
      .getTask(reqTaskId, ctrl.signal)
      .then((d) => {
        if (ctrl.signal.aborted || detailSeqRef.current !== seq || activeTaskIdRef.current !== reqTaskId) {
          return;
        }
        if (!d?.task?.id) {
          setActionError("Received invalid task payload from server");
          return;
        }
        setDetail(d);
        onTaskLoadedRef.current?.(d.task);
      })
      .catch((err) => {
        if (ctrl.signal.aborted || detailSeqRef.current !== seq || activeTaskIdRef.current !== reqTaskId) {
          return;
        }
        if (err instanceof ApiError && err.status === 404) {
          onNotFoundRef.current?.();
        }
      });

    api
      .getDiff(reqTaskId, ctrl.signal)
      .then((df) => {
        if (ctrl.signal.aborted || detailSeqRef.current !== seq || activeTaskIdRef.current !== reqTaskId) {
          return;
        }
        setDiff(df);
      })
      .catch(() => {});

    return () => {
      ctrl.abort();
    };
  }, [taskId, refreshTick]);

  useEffect(() => {
    if (tab === "technical" && liveText && isNearBottomRef.current) {
      bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
    }
  }, [liveText, liveTools.length, tab]);

  if (!detail) {
    return (
      <div className="flex-1 flex items-center justify-center text-zinc-500 text-sm">
        <Loader2 className="w-4 h-4 animate-spin mr-2" /> Loading…
      </div>
    );
  }

  const { task, messages, questions, attachments, events } = detail;
  const isArchived = Boolean(task.archived);
  const isActive = ACTIVE_STATUSES.includes(task.status);
  const canStop = isActive || NEEDS_YOU_STATUSES.includes(task.status);
  const canArchive = ARCHIVABLE_STATUSES.includes(task.status) || isArchived;
  const isTerminalOrArchived =
    isArchived || ["stopped", "failed", "cancelled", "shipped"].includes(task.status);
  const parentMission = task.parent_task_id
    ? allTasks.find((t) => t.id === task.parent_task_id) || null
    : null;
  const childWorkers = allTasks.filter((t) => t.parent_task_id === task.id);
  const unmetPrereqs = task.status === "queued" ? getUnmetPrerequisites(task, allTasks) : [];
  const waitingOnText = formatWaitingOn(unmetPrereqs);
  const openQuestions = isTerminalOrArchived ? [] : questions.filter((q) => !q.answer);
  const persistedTools: ToolEvent[] = events
    .filter((e) => e.kind === "stream.tool")
    .map((e) => e.payload as unknown as ToolEvent);
  const allTools = [...persistedTools, ...liveTools];
  const latestTool = allTools[allTools.length - 1];
  const progressSteps = getProgressSteps(task.status);

  const replyIdlePlaceholder = isArchived
    ? "Restore this archived task to send a follow-up…"
    : task.status === "awaiting_approval"
    ? "Tweak this plan (fast update, no build started yet)…"
    : isActive
    ? "Add a note or adjust direction while it works…"
    : "Ask for a follow-up change or tweak…";
  const replyDictationUi = getDictationInputPresentation(replyDictationPhase, replyIdlePlaceholder);

  // Separate human-facing conversation from internal system/plumbing logs
  const conversationMessages = messages.filter((m) => m.role === "user" || m.role === "assistant");
  const firstUserMessage = conversationMessages.find((m) => m.role === "user");
  const assistantMessages = conversationMessages.filter((m) => m.role === "assistant");
  const systemMessages = messages.filter((m) => m.role === "system");
  const humanizedDiff = humanizeDiffSummary(task.diff_summary);
  const summary = extractExecutiveSummary(messages, task);
  const structuredPlan = extractStructuredPlan(task);
  const hasPlan = Boolean(structuredPlan || task.plan_text);
  const isRevisingPlan = task.status === "planning" && hasPlan;
  const showPlanInOverview = (task.status === "awaiting_approval" || isRevisingPlan) && hasPlan;
  const showSummaryInOverview =
    Boolean(summary) &&
    !showPlanInOverview &&
    (summary?.structured || !["needs_input", "planning", "triaging", "queued", "awaiting_approval"].includes(task.status));

  async function runAction(name: string, fn: () => Promise<unknown>): Promise<boolean> {
    if (actionLockRef.current) return false;
    actionLockRef.current = true;
    setBusy(name);
    setActionError("");
    const reqTaskId = taskId;
    try {
      await fn();
      if (activeTaskIdRef.current !== reqTaskId) {
        return true;
      }
      loadAbortRef.current?.abort();
      const ctrl = new AbortController();
      loadAbortRef.current = ctrl;
      const seq = ++detailSeqRef.current;
      const [d, df] = await Promise.all([
        api.getTask(reqTaskId, ctrl.signal),
        api.getDiff(reqTaskId, ctrl.signal),
      ]);
      if (!ctrl.signal.aborted && detailSeqRef.current === seq && activeTaskIdRef.current === reqTaskId) {
        if (d?.task?.id) {
          setDetail(d);
          onTaskLoadedRef.current?.(d.task);
        }
        setDiff(df);
      }
      return true;
    } catch (e: unknown) {
      if (
        (e instanceof DOMException && e.name === "AbortError") ||
        (e instanceof Error && e.name === "AbortError")
      ) {
        return true;
      }
      if (activeTaskIdRef.current === reqTaskId) {
        setActionError(e instanceof Error ? e.message : "Action failed");
      }
      return false;
    } finally {
      actionLockRef.current = false;
      setBusy("");
    }
  }

  const canSubmitAllAnswers =
    openQuestions.length > 0 &&
    openQuestions.every((q) => Boolean((answers[q.id] || q.recommended || "").trim()));

  async function submitAllAnswers() {
    if (submittingAnswerRef.current || busy === "answer" || !canSubmitAllAnswers) return;
    const payload: Record<string, string> = {};
    for (const q of openQuestions) {
      const val = (answers[q.id] || q.recommended || "").trim();
      if (!val) return;
      payload[q.id] = val;
    }
    submittingAnswerRef.current = true;
    try {
      const ok = await runAction("answer", () => api.answerQuestions(taskId, payload));
      if (ok) {
        setAnswers({});
      }
    } finally {
      submittingAnswerRef.current = false;
    }
  }

  async function sendSteering() {
    if (isArchived || !reply.trim() || replyDictationPhase !== "idle" || actionLockRef.current) return;
    const text = reply.trim();
    const ok = await runAction("message", () => api.sendMessage(taskId, text));
    if (ok) {
      replyRef.current = "";
      setReply("");
    }
  }

  async function sendPlanTweak() {
    if (isArchived || !planTweak.trim() || actionLockRef.current) return;
    const text = planTweak.trim();
    const ok = await runAction("tweak", () => api.sendMessage(taskId, text));
    if (ok) {
      setPlanTweak("");
    }
  }

  async function answerSinglePill(questionId: string, option: string) {
    if (submittingAnswerRef.current || busy === "answer" || !option.trim()) return;
    submittingAnswerRef.current = true;
    try {
      const ok = await runAction("answer", () => api.answerQuestions(taskId, { [questionId]: option.trim() }));
      if (ok) {
        setAnswers({});
      }
    } finally {
      submittingAnswerRef.current = false;
    }
  }

  function showReplyVoiceError(msg: string) {
    if (replyErrTimerRef.current !== null) {
      window.clearTimeout(replyErrTimerRef.current);
      replyErrTimerRef.current = null;
    }
    setReplyVoiceError(msg);
    if (msg) {
      replyErrTimerRef.current = window.setTimeout(() => {
        setReplyVoiceError((cur) => (cur === msg ? "" : cur));
        replyErrTimerRef.current = null;
      }, 4500);
    }
  }

  function startReplyDictationSession() {
    const el = replyInputRef.current;
    const curVal = el ? el.value : replyRef.current;
    const start = el?.selectionStart ?? curVal.length;
    const end = el?.selectionEnd ?? start;
    replySessionRef.current = createDictationSession(curVal, start, end);
  }

  function handleReplyLiveTranscript(text: string) {
    const prev = replyRef.current;
    const curSession =
      replySessionRef.current ?? createDictationSession(prev, prev.length, prev.length);
    const el = replyInputRef.current;
    const wasAtLiveEnd =
      !el ||
      document.activeElement !== el ||
      (el.selectionStart === el.selectionEnd &&
        Math.abs((el.selectionStart ?? curSession.lastCursor) - curSession.lastCursor) <= 1);

    const { nextValue, nextSession, nextCursor } = applyLiveSegment(prev, curSession, text);
    replySessionRef.current = nextSession;
    replyRef.current = nextValue;
    setReply(nextValue);

    requestAnimationFrame(() => {
      const target = replyInputRef.current;
      if (target && wasAtLiveEnd && document.activeElement === target) {
        target.setSelectionRange(nextCursor, nextCursor);
      }
    });
  }

  function handleReplyCommitSegment() {
    if (replySessionRef.current) {
      replySessionRef.current = commitLiveSegment(replySessionRef.current);
    }
  }

  function handleReplySessionEnd() {
    const session = replySessionRef.current;
    replySessionRef.current = null;
    requestAnimationFrame(() => {
      const el = replyInputRef.current;
      if (el && session) {
        el.focus();
        const pos = Math.min(session.lastCursor, el.value.length);
        el.setSelectionRange(pos, pos);
      }
    });
  }

  function handleReplyCancelDictation() {
    const session = replySessionRef.current;
    replySessionRef.current = null;
    if (!session) return;
    const { nextValue, selStart, selEnd } = revertDictationSession(replyRef.current, session);
    replyRef.current = nextValue;
    setReply(nextValue);
    requestAnimationFrame(() => {
      const el = replyInputRef.current;
      if (el) {
        el.focus();
        el.setSelectionRange(selStart, selEnd);
      }
    });
  }

  function renderProposedPlanCard(showApprovalBar: boolean) {
    return (
      <ProposedPlanCard
        task={task}
        structuredPlan={structuredPlan}
        showApprovalBar={showApprovalBar}
        isRevisingPlan={isRevisingPlan}
        busy={busy}
        planTweak={planTweak}
        onPlanTweakChange={setPlanTweak}
        onApprove={() => runAction("approve", () => api.approvePlan(taskId))}
        onSendPlanTweak={sendPlanTweak}
      />
    );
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
              <div className="flex items-center gap-x-2 gap-y-1 mt-1 text-xs text-zinc-500 flex-wrap">
                {task.project_name && (
                  <>
                    <span className="text-zinc-300 font-medium">{task.project_name}</span>
                    <span>·</span>
                  </>
                )}
                <StarterBadge
                  createdBy={task.created_by}
                  currentActor={currentActor}
                  variant="detail"
                />
                {humanizedDiff && <span>· {humanizedDiff}</span>}
                {task.duration_seconds !== undefined && task.duration_seconds > 0 && (
                  <span>· {formatDuration(task.duration_seconds)}</span>
                )}
                {task.estimated_cost_usd !== undefined && task.estimated_cost_usd > 0 && (
                  <span title="Estimated API-equivalent token value">
                    · ~${task.estimated_cost_usd.toFixed(2)} API value
                  </span>
                )}
                <span>· Updated {timeAgo(task.updated_at)}</span>
              </div>
            </div>
          </div>

          {/* Plain-English Actions */}
          <div className="flex items-center gap-1.5 flex-wrap">
            {canStop && (
              <button
                onClick={() => runAction("stop", () => api.stopTask(taskId))}
                disabled={busy === "stop"}
                className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-1.5 text-xs font-medium text-rose-300 hover:bg-rose-500/20"
              >
                <Square className="w-3 h-3 fill-current" /> Stop
              </button>
            )}
            {task.status === "awaiting_approval" && !isArchived && (
              <button
                onClick={() => runAction("approve", () => api.approvePlan(taskId))}
                disabled={busy === "approve"}
                className="inline-flex items-center gap-1.5 rounded-lg bg-zinc-100 px-3 py-1.5 text-xs font-semibold text-zinc-950 hover:bg-white"
              >
                <Check className="w-3.5 h-3.5" /> Approve & Start
              </button>
            )}
            {task.worktree_path && !isArchived && task.status === "ready" && (
              <button
                onClick={() => runAction("ship", () => api.shipTask(taskId, { push: true, run_deploy: true }))}
                disabled={busy === "ship"}
                className="inline-flex items-center gap-1.5 rounded-lg bg-zinc-100 px-3 py-1.5 text-xs font-semibold text-zinc-950 hover:bg-white disabled:opacity-50"
              >
                {busy === "ship" ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <GitMerge className="w-3.5 h-3.5" />}
                Publish
              </button>
            )}
            {task.worktree_path && !isActive && !isArchived && task.status === "ready" && (
              <button
                onClick={() => runAction("pr", () => api.createPr(taskId))}
                disabled={busy === "pr"}
                className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-2.5 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-800"
                title="Open a GitHub Pull Request for review"
              >
                {busy === "pr" ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <GitPullRequest className="w-3.5 h-3.5" />}
                Review Link
              </button>
            )}
            {task.pr_url && (
              <a
                href={task.pr_url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 rounded-lg border border-zinc-700 bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-200 hover:bg-zinc-800"
              >
                GitHub Review <ExternalLink className="w-3 h-3" />
              </a>
            )}
            {!isActive && !isArchived && (task.status === "failed" || task.status === "stopped") && (
              <button
                onClick={() => runAction("retry", () => api.retryTask(taskId, true))}
                disabled={busy === "retry"}
                className="inline-flex items-center gap-1 rounded-lg border border-zinc-700 bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-200 hover:bg-zinc-800"
              >
                <RotateCcw className="w-3.5 h-3.5" /> Try Again
              </button>
            )}
            {canArchive && (
              <button
                onClick={() => runAction("archive", () => api.archiveTask(taskId, !isArchived))}
                disabled={busy === "archive"}
                className="inline-flex items-center gap-1 rounded-lg border border-zinc-800 bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-300 hover:text-zinc-100 hover:bg-zinc-800"
                title={isArchived ? "Restore to activity feed" : "Archive sprint (keeps usage history)"}
              >
                {busy === "archive" ? (
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                ) : isArchived ? (
                  <ArchiveRestore className="w-3.5 h-3.5" />
                ) : (
                  <Archive className="w-3.5 h-3.5" />
                )}
                {isArchived ? "Restore" : "Archive"}
              </button>
            )}
            <button
              onClick={async () => {
                if (actionLockRef.current) return;
                if (!confirm("Delete this task?")) return;
                actionLockRef.current = true;
                setBusy("delete");
                setActionError("");
                try {
                  await api.deleteTask(taskId);
                  onDeleted();
                } catch (e: unknown) {
                  setActionError(e instanceof Error ? e.message : "Failed to delete task");
                } finally {
                  actionLockRef.current = false;
                  setBusy("");
                }
              }}
              disabled={busy === "delete"}
              className="rounded-lg p-1.5 text-zinc-500 hover:text-rose-400 hover:bg-zinc-900 disabled:opacity-40"
              title="Delete"
            >
              <Trash2 className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>

        {/* Visual 4-Step Progress Stepper */}
        <div className="mt-3.5 grid grid-cols-4 gap-2">
          {progressSteps.map((step, idx) => (
            <div key={step.id} className="space-y-1">
              <div
                className={`h-1 rounded-full transition-colors ${
                  step.state === "done"
                    ? "bg-emerald-400/90"
                    : step.state === "active"
                    ? "bg-zinc-200 animate-pulse"
                    : step.state === "attention"
                    ? "bg-amber-400"
                    : "bg-zinc-800"
                }`}
              />
              <div className="flex items-center gap-1 text-[11px]">
                <span
                  className={
                    step.state === "done"
                      ? "text-zinc-300"
                      : step.state === "active"
                      ? "text-zinc-100 font-medium"
                      : step.state === "attention"
                      ? "text-amber-300 font-medium"
                      : "text-zinc-600"
                  }
                >
                  {idx + 1}. {step.label}
                </span>
              </div>
            </div>
          ))}
        </div>

        {/* Sub-tabs */}
        <div className="flex items-center gap-1 mt-3 -mb-3.5 overflow-x-auto">
          <button
            onClick={() => setTab("overview")}
            className={`inline-flex items-center gap-1.5 px-3 py-2 text-xs font-medium border-b-2 transition whitespace-nowrap ${
              tab === "overview"
                ? "border-zinc-100 text-zinc-100"
                : "border-transparent text-zinc-500 hover:text-zinc-300"
            }`}
          >
            <MessageSquare className="w-3.5 h-3.5" />
            Overview
          </button>
          <button
            onClick={() => setTab("technical")}
            className={`inline-flex items-center gap-1.5 px-3 py-2 text-xs font-medium border-b-2 transition whitespace-nowrap ${
              tab === "technical"
                ? "border-zinc-100 text-zinc-100"
                : "border-transparent text-zinc-500 hover:text-zinc-300"
            }`}
          >
            <Terminal className="w-3.5 h-3.5" />
            Technical Log
            {allTools.length > 0 && (
              <span className="rounded bg-zinc-800 px-1.5 py-0.2 text-[10px] font-mono text-zinc-400">
                {allTools.length}
              </span>
            )}
          </button>
          <button
            onClick={() => setTab("diff")}
            className={`inline-flex items-center gap-1.5 px-3 py-2 text-xs font-medium border-b-2 transition whitespace-nowrap ${
              tab === "diff"
                ? "border-zinc-100 text-zinc-100"
                : "border-transparent text-zinc-500 hover:text-zinc-300"
            }`}
          >
            <FileCode2 className="w-3.5 h-3.5" />
            Code Changes
            {diff && diff.files.length > 0 && (
              <span className="ml-1 font-mono text-[11px] text-emerald-400">
                +{diff.additions} <span className="text-rose-400">-{diff.deletions}</span>
              </span>
            )}
          </button>
          {hasPlan && (
            <button
              onClick={() => setTab("plan")}
              className={`inline-flex items-center gap-1.5 px-3 py-2 text-xs font-medium border-b-2 transition whitespace-nowrap ${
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
      <div
        ref={bodyScrollRef}
        onScroll={() => {
          const el = bodyScrollRef.current;
          if (!el) return;
          isNearBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 96;
        }}
        className="flex-1 overflow-y-auto px-4 sm:px-6 py-5 space-y-4"
      >
        {tab === "overview" && (
          <>
            {isArchived && (
              <div className="rounded-xl border border-zinc-800 bg-zinc-900/50 px-4 py-2.5 flex items-center justify-between gap-2 text-xs text-zinc-400">
                <span>This task is archived. Restore it to retry, publish, or send follow-up instructions.</span>
                <button
                  type="button"
                  onClick={() => runAction("archive", () => api.archiveTask(taskId, false))}
                  disabled={busy === "archive"}
                  className="inline-flex items-center gap-1 rounded-md border border-zinc-700 bg-zinc-900 px-2.5 py-1 text-[11px] font-medium text-zinc-200 hover:bg-zinc-800 shrink-0"
                >
                  <ArchiveRestore className="w-3 h-3" />
                  Restore
                </button>
              </div>
            )}

            {/* Error Banner (Plain + 1-click drilldown to Technical Log) */}
            {(task.error || actionError) && (
              <div className="rounded-xl border border-rose-500/30 bg-rose-500/5 p-4 space-y-2">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2 text-xs font-semibold text-rose-300">
                    <AlertCircle className="w-4 h-4 shrink-0" />
                    Something needs attention
                  </div>
                  <button
                    onClick={() => setTab("technical")}
                    className="text-[11px] text-zinc-400 hover:text-zinc-100 underline"
                  >
                    Inspect technical log
                  </button>
                </div>
                <p className="text-xs text-rose-200/90 font-mono whitespace-pre-wrap break-words">
                  {actionError || task.error}
                </p>
              </div>
            )}

            {/* Live Plain-English Status Card */}
            {isActive && (
              <div className="rounded-xl border border-zinc-800 bg-[#111114] px-4 py-3.5 space-y-2">
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <div className="flex items-center gap-2 text-xs font-medium text-zinc-100">
                    {unmetPrereqs.length > 0 ? (
                      <Clock className="w-3.5 h-3.5 text-zinc-400 shrink-0" />
                    ) : (
                      <Loader2 className="w-3.5 h-3.5 text-emerald-400 animate-spin shrink-0" />
                    )}
                    <span>
                      {unmetPrereqs.length > 0
                        ? waitingOnText
                        : latestTool
                        ? humanizeTool(latestTool)
                        : humanizePhase(task.status)}
                    </span>
                  </div>
                  <button
                    onClick={() => setTab("technical")}
                    className="text-[11px] text-zinc-500 hover:text-zinc-200 transition"
                  >
                    View live technical log →
                  </button>
                </div>
                {unmetPrereqs.length > 0 ? (
                  <div className="flex items-center gap-1.5 flex-wrap text-xs text-zinc-400">
                    <span>Queued until prerequisites finish:</span>
                    {unmetPrereqs.map((dep) => (
                      <button
                        key={dep.id}
                        type="button"
                        onClick={() => onSelectTask(dep.id)}
                        className="inline-flex items-center gap-1 rounded-md border border-zinc-800 bg-zinc-900 px-2 py-0.5 text-[11px] text-zinc-200 hover:border-zinc-700 hover:text-white transition"
                      >
                        {dep.status && <StatusDot status={dep.status} />}
                        <span>{dep.title}</span>
                      </button>
                    ))}
                  </div>
                ) : (
                  <p className="text-xs text-zinc-500">{humanizePhase(task.status)}</p>
                )}
              </div>
            )}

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
                      Parallel workstreams ({childWorkers.length})
                    </div>
                    <span className="text-xs text-zinc-400 tabular-nums">
                      {readyCount} of {childWorkers.length} complete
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
                    {childWorkers.map((w) => {
                      const wUnmet = w.status === "queued" ? getUnmetPrerequisites(w, allTasks) : [];
                      const wWaiting = formatWaitingOn(wUnmet);
                      return (
                        <button
                          key={w.id}
                          onClick={() => onSelectTask(w.id)}
                          className="flex items-center justify-between gap-2 rounded-lg border border-zinc-800/80 bg-[#0b0b0e] px-3 py-2 text-left hover:border-zinc-700 hover:bg-zinc-900/70 transition"
                        >
                          <div className="flex items-center gap-2 min-w-0">
                            <StatusDot status={w.status} />
                            <div className="min-w-0">
                              <div className="text-xs font-medium text-zinc-100 truncate">{w.title}</div>
                              {wWaiting ? (
                                <div className="text-[11px] text-zinc-400 truncate">{wWaiting}</div>
                              ) : w.diff_summary ? (
                                <div className="text-[11px] text-zinc-500 truncate">
                                  {humanizeDiffSummary(w.diff_summary)}
                                </div>
                              ) : null}
                            </div>
                          </div>
                          <StatusBadge status={w.status} compact />
                        </button>
                      );
                    })}
                  </div>
                </div>
              );
            })()}

            {/* Open Questions Banner */}
            {openQuestions.length > 0 && (
              <div className="rounded-xl border border-amber-500/35 bg-amber-500/[0.04] p-4 sm:p-5 space-y-4">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2 text-amber-300 text-sm font-semibold">
                    <HelpCircle className="w-4 h-4" />
                    Quick question{openQuestions.length > 1 ? `s (${openQuestions.length})` : ""} before continuing
                  </div>
                  {openQuestions.length === 1 && (
                    <span className="text-[11px] text-zinc-500">Click an option to continue</span>
                  )}
                </div>
                <div className="space-y-3">
                  {openQuestions.map((q) => {
                    const current = answers[q.id] ?? "";
                    const singleQuestion = openQuestions.length === 1;
                    return (
                      <div key={q.id} className="rounded-lg border border-zinc-800/90 bg-[#111114] p-3.5 space-y-2.5">
                        <div className="space-y-1">
                          <p className="text-sm text-zinc-100 font-medium leading-snug">{q.prompt}</p>
                          {q.why && (
                            <p className="text-xs text-zinc-400 leading-relaxed">{q.why}</p>
                          )}
                        </div>
                        {q.options.length > 0 && (
                          <div className="flex flex-wrap gap-2">
                            {q.options.map((opt) => {
                              const isRec = opt === q.recommended;
                              const selected = !singleQuestion && (current || q.recommended) === opt;
                              return (
                                <button
                                  key={opt}
                                  type="button"
                                  disabled={busy === "answer"}
                                  onClick={() => {
                                    if (singleQuestion) {
                                      answerSinglePill(q.id, opt);
                                    } else {
                                      setAnswers((p) => ({ ...p, [q.id]: opt }));
                                    }
                                  }}
                                  className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-xs transition disabled:opacity-50 ${
                                    selected
                                      ? "border-amber-400 bg-amber-400/20 text-amber-100 font-medium"
                                      : isRec
                                      ? "border-amber-400/45 bg-amber-400/10 text-amber-100 hover:bg-amber-400/20 hover:border-amber-400/70 font-medium"
                                      : "border-zinc-700/90 bg-zinc-900/90 text-zinc-200 hover:border-zinc-500 hover:bg-zinc-800"
                                  }`}
                                >
                                  {selected && <Check className="w-3 h-3 text-amber-300" />}
                                  <span>{opt}</span>
                                  {isRec && (
                                    <span className="rounded-full bg-amber-400/15 px-1.5 py-0.2 text-[10px] font-medium text-amber-300">
                                      Recommended
                                    </span>
                                  )}
                                </button>
                              );
                            })}
                          </div>
                        )}
                        <div className="flex items-center gap-2 pt-0.5">
                          <input
                            ref={(el) => {
                              questionInputRefs.current[q.id] = el;
                            }}
                            type="text"
                            value={current}
                            onChange={(e) => setAnswers((p) => ({ ...p, [q.id]: e.target.value }))}
                            onKeyDown={(e) => {
                              if (e.key === "Enter") {
                                if (singleQuestion) {
                                  const val = current.trim() || q.recommended || "";
                                  if (val) answerSinglePill(q.id, val);
                                } else if (e.metaKey || e.ctrlKey) {
                                  e.preventDefault();
                                  if (canSubmitAllAnswers) submitAllAnswers();
                                } else {
                                  e.preventDefault();
                                  const qIdx = openQuestions.findIndex((item) => item.id === q.id);
                                  const remaining = [
                                    ...openQuestions.slice(qIdx + 1),
                                    ...openQuestions.slice(0, qIdx),
                                  ];
                                  const nextUnanswered = remaining.find(
                                    (item) => !(answers[item.id] || item.recommended || "").trim()
                                  );
                                  const nextTarget = nextUnanswered || openQuestions[qIdx + 1];
                                  if (nextTarget && questionInputRefs.current[nextTarget.id]) {
                                    questionInputRefs.current[nextTarget.id]?.focus();
                                  } else {
                                    submitAnswersBtnRef.current?.focus();
                                  }
                                }
                              }
                            }}
                            placeholder={
                              q.options.length > 0
                                ? "Or type a custom answer..."
                                : "Type your answer..."
                            }
                            className="flex-1 rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-1.5 text-xs text-zinc-100 placeholder-zinc-500 focus:outline-none focus:border-amber-400"
                          />
                          {singleQuestion && (
                            <button
                              type="button"
                              onClick={() => answerSinglePill(q.id, current.trim() || q.recommended || "")}
                              disabled={busy === "answer" || (!current.trim() && !q.recommended)}
                              className="inline-flex items-center gap-1.5 rounded-lg bg-amber-400 px-3 py-1.5 text-xs font-semibold text-zinc-950 hover:bg-amber-300 disabled:opacity-40"
                            >
                              {busy === "answer" ? <Loader2 className="w-3 h-3 animate-spin" /> : <Send className="w-3 h-3" />}
                              Reply
                            </button>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
                {openQuestions.length > 1 && (
                  <button
                    ref={submitAnswersBtnRef}
                    onClick={submitAllAnswers}
                    disabled={busy === "answer" || !canSubmitAllAnswers}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-amber-400 px-3.5 py-1.5 text-xs font-semibold text-zinc-950 hover:bg-amber-300 disabled:opacity-40 disabled:cursor-not-allowed"
                  >
                    {busy === "answer" ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Send className="w-3.5 h-3.5" />}
                    Submit &amp; Continue
                  </button>
                )}
              </div>
            )}

            {/* Structured Proposed Plan Card in Overview while reviewing or refining */}
            {showPlanInOverview && renderProposedPlanCard(true)}

            {/* Attachments */}
            {attachments.length > 0 && (
              <div className="flex flex-wrap gap-2">
                {attachments.map((att) =>
                  att.mime.startsWith("image/") ? (
                    <a key={att.id} href={`/api/attachments/${encodeURIComponent(att.id)}`} target="_blank" rel="noreferrer">
                      <img
                        src={`/api/attachments/${encodeURIComponent(att.id)}`}
                        alt={att.filename}
                        className="h-24 rounded-lg border border-zinc-800 object-cover hover:border-zinc-600"
                      />
                    </a>
                  ) : (
                    <a
                      key={att.id}
                      href={`/api/attachments/${encodeURIComponent(att.id)}`}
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

            {/* Clean Executive Summary Card (Scannable in 3 Seconds) */}
            {showSummaryInOverview && summary && (
              <div className="rounded-xl border border-zinc-800 bg-[#111114] p-4 sm:p-5 space-y-3.5">
                <div className="flex items-start justify-between gap-2">
                  <div className="space-y-1">
                    <div className="text-[11px] font-medium text-zinc-500">Summary</div>
                    <p className="text-[15px] font-medium text-zinc-100 leading-snug">
                      {summary.headline}
                    </p>
                  </div>
                  {!isActive && (
                    <button
                      onClick={() => runAction("summarize", () => api.summarizeTask(taskId, true))}
                      disabled={busy === "summarize"}
                      className="text-[11px] text-zinc-500 hover:text-zinc-200 transition shrink-0"
                      title="Regenerate plain-English summary"
                    >
                      {busy === "summarize" ? "Summarizing…" : summary.structured ? "Refresh" : "Summarize"}
                    </button>
                  )}
                </div>

                {summary.highlights.length > 0 && (
                  <ul className="space-y-2 pt-0.5">
                    {summary.highlights.map((item, idx) => (
                      <li key={idx} className="flex items-start gap-2.5 text-[13px] text-zinc-300 leading-relaxed">
                        <Check className="w-3.5 h-3.5 text-emerald-400/90 mt-1 shrink-0" />
                        <span>{item}</span>
                      </li>
                    ))}
                  </ul>
                )}

                {summary.whyItMatters && (
                  <p className="text-xs text-zinc-400 leading-relaxed pt-0.5">
                    <span className="text-zinc-500 font-medium">Why it matters: </span>
                    {summary.whyItMatters}
                  </p>
                )}

                {(summary.verified || humanizedDiff) && (
                  <div className="pt-2.5 border-t border-zinc-800/70 flex items-center justify-between gap-2 flex-wrap text-xs text-zinc-400">
                    <span>{summary.verified || humanizedDiff}</span>
                    {diff && diff.files.length > 0 && (
                      <button
                        onClick={() => setTab("diff")}
                        className="text-zinc-400 hover:text-zinc-100 transition"
                      >
                        View {diff.files.length} changed {diff.files.length === 1 ? "file" : "files"} →
                      </button>
                    )}
                  </div>
                )}
              </div>
            )}

            {/* Collapsible Original Request (keeps Overview clutter-free) */}
            {firstUserMessage && (
              <div className="rounded-xl border border-zinc-800/80 bg-zinc-950/60 overflow-hidden">
                <button
                  type="button"
                  onClick={() => setShowRequest((v) => !v)}
                  className="w-full flex items-center justify-between gap-2 px-4 py-2.5 text-left hover:bg-zinc-900/50 transition"
                >
                  <div className="flex items-center gap-2 min-w-0">
                    {showRequest ? (
                      <ChevronDown className="w-3.5 h-3.5 text-zinc-500 shrink-0" />
                    ) : (
                      <ChevronRight className="w-3.5 h-3.5 text-zinc-500 shrink-0" />
                    )}
                    <span className="text-xs font-medium text-zinc-300 shrink-0">Original request</span>
                    {!showRequest && (
                      <span className="text-xs text-zinc-500 truncate">
                        {firstUserMessage.content.replace(/\s+/g, " ").slice(0, 90)}
                      </span>
                    )}
                  </div>
                  <span className="text-[11px] text-zinc-500 shrink-0">{timeAgo(firstUserMessage.created_at)}</span>
                </button>
                {showRequest && (
                  <div className="border-t border-zinc-800/70 px-4 py-3 text-[13px] text-zinc-300 whitespace-pre-wrap leading-relaxed">
                    {firstUserMessage.content}
                  </div>
                )}
              </div>
            )}

            {/* Collapsible Detailed Notes & Conversation */}
            {assistantMessages.length > 0 && (
              <div className="rounded-xl border border-zinc-800/80 bg-zinc-950/40 overflow-hidden">
                <button
                  type="button"
                  onClick={() => setShowFullNotes((v) => !v)}
                  className="w-full flex items-center justify-between gap-2 px-4 py-2.5 text-left hover:bg-zinc-900/50 transition"
                >
                  <div className="flex items-center gap-2">
                    {showFullNotes ? (
                      <ChevronDown className="w-3.5 h-3.5 text-zinc-500 shrink-0" />
                    ) : (
                      <ChevronRight className="w-3.5 h-3.5 text-zinc-500 shrink-0" />
                    )}
                    <span className="text-xs font-medium text-zinc-300">
                      Detailed notes & conversation ({conversationMessages.length})
                    </span>
                  </div>
                  <span className="text-[11px] text-zinc-500">
                    {showFullNotes ? "Hide" : "Expand"}
                  </span>
                </button>
                {showFullNotes && (
                  <div className="border-t border-zinc-800/70 p-4 space-y-3">
                    {conversationMessages.map((m) => (
                      <div
                        key={m.id}
                        className={`rounded-lg px-3.5 py-3 ${
                          m.role === "user"
                            ? "bg-zinc-900/90 border border-zinc-800 text-zinc-100"
                            : "bg-[#111114] border border-zinc-800/80 text-zinc-200"
                        }`}
                      >
                        <div className="flex items-center justify-between text-[11px] text-zinc-500 mb-2">
                          {(() => {
                            if (m.role !== "user") {
                              return <span className="font-medium text-zinc-400">Swarm Update</span>;
                            }
                            const authorInfo = formatStarter(m.author || task.created_by, currentActor);
                            return (
                              <span
                                className="font-medium text-zinc-400"
                                title={authorInfo.tooltip}
                              >
                                {authorInfo.detailLabel}
                              </span>
                            );
                          })()}
                          <span>{timeAgo(m.created_at)}</span>
                        </div>
                        {m.role === "assistant" ? (
                          <MarkdownView content={m.content} />
                        ) : (
                          <p className="text-[13px] text-zinc-100 whitespace-pre-wrap leading-relaxed">{m.content}</p>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}

            {/* Quiet Summary Footer Link to Technical Details */}
            {(allTools.length > 0 || systemMessages.length > 0) && (
              <div className="pt-1 flex items-center justify-between text-xs text-zinc-500 border-t border-zinc-800/60">
                <span>
                  {allTools.length} automated actions recorded
                  {diff && diff.files.length > 0 ? ` · ${diff.files.length} files modified` : ""}
                </span>
                <button
                  onClick={() => setTab("technical")}
                  className="text-zinc-400 hover:text-zinc-100 transition"
                >
                  Open technical details →
                </button>
              </div>
            )}
          </>
        )}

        {tab === "technical" && (
          <div className="space-y-4">
            {/* Developer Metadata Bar */}
            <div className="rounded-xl border border-zinc-800 bg-[#111114] p-3.5 flex flex-wrap items-center gap-x-4 gap-y-1.5 text-xs text-zinc-400 font-mono">
              <span>Started by: {task.created_by || "owner"}</span>
              <span>Backend: {task.backend}{task.model ? `/${task.model}` : ""}</span>
              {task.branch && (
                <span className="inline-flex items-center gap-1">
                  <GitBranch className="w-3 h-3" /> {task.branch}
                </span>
              )}
              {task.head_commit && <span>HEAD: {task.head_commit.slice(0, 8)}</span>}
              {(task.input_tokens > 0 || task.output_tokens > 0) && (
                <span>
                  {formatTokens(task.input_tokens + task.output_tokens)} tokens
                  {task.cost_usd > 0 ? ` · $${task.cost_usd.toFixed(2)}` : ""}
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
                  const summary =
                    (t.parameters?.CommandLine as string) ||
                    (t.parameters?.command as string) ||
                    (t.parameters?.Path as string) ||
                    (t.parameters?.file_path as string) ||
                    JSON.stringify(t.parameters || {}).slice(0, 90);
                  return (
                    <div
                      key={absIdx}
                      className="rounded-lg border border-zinc-800/80 bg-zinc-950/70 text-xs overflow-hidden"
                    >
                      <button
                        type="button"
                        onClick={() => setExpandedTools((p) => ({ ...p, [absIdx]: !open }))}
                        className="w-full flex items-center justify-between gap-2 px-3 py-1.5 text-left hover:bg-zinc-900/60"
                      >
                        <div className="flex items-center gap-2 min-w-0">
                          {open ? <ChevronDown className="w-3.5 h-3.5 text-zinc-500 shrink-0" /> : <ChevronRight className="w-3.5 h-3.5 text-zinc-500 shrink-0" />}
                          <Terminal className={`w-3.5 h-3.5 shrink-0 ${t.error ? "text-rose-400" : t.state === "ACTIVE" ? "text-zinc-300 animate-pulse" : "text-emerald-400"}`} />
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
            ) : (
              <div className="rounded-xl border border-zinc-800 bg-zinc-950/50 p-8 text-center text-xs text-zinc-500">
                No tool activity recorded yet.
              </div>
            )}
            <div ref={bottomRef} />
          </div>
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
                    <div className="text-[11px] uppercase tracking-wider text-zinc-500 font-semibold">Checkpoints</div>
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
          hasPlan ? (
            renderProposedPlanCard(true)
          ) : (
            <div className="rounded-xl border border-zinc-800 bg-zinc-950/50 p-8 text-center text-sm text-zinc-500">
              No plan recorded yet.
            </div>
          )
        )}
      </div>

      {/* Sticky Follow-up Bar */}
      <div className="border-t border-zinc-800 bg-[#0c0c0f] p-3 px-4 sm:px-6">
        {replyVoiceError && <p className="text-xs text-rose-400 mb-1.5">{replyVoiceError}</p>}
        <div className="flex items-center gap-2">
          <div
            data-dictation-phase={replyDictationPhase}
            data-dictation-locked={replyDictationUi.isLocked ? "true" : undefined}
            onMouseDown={(e) => {
              if (e.target !== replyInputRef.current) {
                e.preventDefault();
                replyInputRef.current?.focus();
              }
            }}
            className={`relative flex-1 flex items-center gap-2 rounded-lg border px-3.5 transition-all duration-200 ${
              replyDictationPhase === "recording"
                ? "border-rose-500/45 bg-zinc-900/60 ring-1 ring-rose-500/20 shadow-[0_0_20px_-10px_rgba(244,63,94,0.45)]"
                : replyDictationPhase === "transcribing"
                ? "border-rose-400/35 bg-zinc-900/60 ring-1 ring-rose-400/15"
                : "border-zinc-800 bg-zinc-950 focus-within:border-zinc-600"
            }`}
          >
            <input
              ref={replyInputRef}
              type="text"
              value={reply}
              disabled={isArchived}
              readOnly={replyDictationUi.isLocked}
              aria-readonly={replyDictationUi.isLocked || undefined}
              onChange={(e) => {
                if (replyDictationUi.isLocked || isArchived) return;
                const nextVal = e.target.value;
                replyRef.current = nextVal;
                setReply(nextVal);
              }}
              onKeyDown={(e) => {
                if (isArchived) return;
                if (e.altKey && e.code === "Space") {
                  e.preventDefault();
                  replyDictationRef.current?.toggle();
                  return;
                }
                if (e.key === "Escape" && replyDictationRef.current?.isRecording()) {
                  e.preventDefault();
                  replyDictationRef.current.cancel();
                  return;
                }
                if (replyDictationUi.isLocked) {
                  return;
                }
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  sendSteering();
                }
              }}
              placeholder={replyDictationUi.placeholder}
              aria-busy={replyDictationUi.isTranscribing || undefined}
              data-dictation-phase={replyDictationPhase}
              data-dictation-locked={replyDictationUi.isLocked ? "true" : undefined}
              className={`flex-1 min-w-0 bg-transparent py-2 text-sm focus:outline-none transition-colors ${
                replyDictationUi.isLocked || isArchived
                  ? "text-zinc-500 placeholder-zinc-600 cursor-not-allowed opacity-70"
                  : "text-zinc-100 placeholder-zinc-500"
              }`}
            />
          </div>
          <DictationButton
            ref={replyDictationRef}
            onBeforeStart={startReplyDictationSession}
            onLiveTranscript={handleReplyLiveTranscript}
            onCommitSegment={handleReplyCommitSegment}
            onSessionEnd={handleReplySessionEnd}
            onCancel={handleReplyCancelDictation}
            onPhaseChange={setReplyDictationPhase}
            onError={showReplyVoiceError}
            disabled={busy === "message" || isArchived}
            compact
          />
          <button
            onClick={sendSteering}
            disabled={isArchived || !reply.trim() || busy === "message" || replyDictationUi.isLocked}
            className="inline-flex items-center gap-1.5 rounded-lg bg-zinc-100 px-3.5 py-2 text-xs font-semibold text-zinc-950 hover:bg-white disabled:opacity-40"
          >
            {busy === "message" ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Send className="w-3.5 h-3.5" />}
            {task.status === "awaiting_approval" ? "Update Plan" : "Send"}
          </button>
        </div>
      </div>
    </div>
  );
}
