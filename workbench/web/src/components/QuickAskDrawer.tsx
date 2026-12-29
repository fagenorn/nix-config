import { useEffect, useRef, useState } from "react";
import {
  ArrowRight,
  ArrowUp,
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  History,
  Loader2,
  MessageSquare,
  Plus,
  RefreshCw,
  RotateCcw,
  Square,
  Trash2,
  X,
} from "lucide-react";
import {
  applyLiveSegment,
  commitLiveSegment,
  createDictationSession,
  type DictationPhase,
  getDictationInputPresentation,
  type LiveDictationSession,
  revertDictationSession,
} from "../audio/voiceCapture";
import type { AskLiveStatus, AskThread, AskTool, Project } from "../types";
import { DictationButton, type DictationHandle } from "./DictationButton";
import { MarkdownView } from "./MarkdownView";
import { timeAgo } from "./StatusBadge";
import { humanizeAskPhase, humanizeTool } from "./humanize";

interface Props {
  open: boolean;
  projects: Project[];
  projectId: string;
  activeThread: AskThread | null;
  history: AskThread[];
  streamingText: string;
  liveTools: AskTool[];
  liveStatus: AskLiveStatus | null;
  onClose: () => void;
  onChangeProject: (projectId: string) => void;
  onSelectThread: (threadId: string) => void;
  onNewThread: () => void;
  onSubmitQuestion: (question: string, projectId: string, threadId?: string) => Promise<void>;
  onStop: (threadId: string) => Promise<void>;
  onDeleteThread: (threadId: string) => Promise<void>;
  onTurnIntoSprint: (thread: AskThread, instructions?: string) => Promise<void>;
}

function formatDurationSeconds(sec?: number): string {
  if (typeof sec !== "number" || !Number.isFinite(sec) || sec <= 0) return "";
  if (sec < 60) return `${sec.toFixed(1)}s`;
  const mins = Math.floor(sec / 60);
  const rem = Math.round(sec % 60);
  return `${mins}m ${rem}s`;
}

function ElapsedClock({
  startedAt,
  fallbackStartMs,
}: {
  startedAt?: string;
  fallbackStartMs: number;
}) {
  const [elapsedMs, setElapsedMs] = useState(() => {
    const parsed = startedAt ? Date.parse(startedAt) : Number.NaN;
    const baseMs = Number.isNaN(parsed) ? fallbackStartMs : parsed;
    return Math.max(0, Date.now() - baseMs);
  });

  useEffect(() => {
    const parsed = startedAt ? Date.parse(startedAt) : Number.NaN;
    const baseMs = Number.isNaN(parsed) ? fallbackStartMs : parsed;
    setElapsedMs(Math.max(0, Date.now() - baseMs));
    const timer = window.setInterval(() => {
      setElapsedMs(Math.max(0, Date.now() - baseMs));
    }, 100);
    return () => window.clearInterval(timer);
  }, [startedAt, fallbackStartMs]);

  return (
    <span className="font-mono text-[11px] tabular-nums text-zinc-400 shrink-0">
      {(elapsedMs / 1000).toFixed(1)}s
    </span>
  );
}

function getStarterQuestions(project: Project | null): string[] {
  const name = project?.name || "this project";
  const stackLow = `${project?.stack || ""} ${name}`.toLowerCase();

  let third = "Check live status, metrics, or open pull requests";
  if (stackLow.includes("nix") || stackLow.includes("darwin")) {
    third = `Which services, hosts, and commands are configured in ${name}?`;
  } else if (stackLow.includes("jarbird")) {
    third = "How many users signed up this week?";
  }

  return [
    `How is ${name} structured and where does the core logic live?`,
    `What changed most recently in ${name}?`,
    third,
  ];
}

export function QuickAskDrawer({
  open,
  projects,
  projectId,
  activeThread,
  history,
  streamingText,
  liveTools,
  liveStatus,
  onClose,
  onChangeProject,
  onSelectThread,
  onNewThread,
  onSubmitQuestion,
  onStop,
  onDeleteThread,
  onTurnIntoSprint,
}: Props) {
  const [input, setInput] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const sendingRef = useRef(false);
  const startingSprintRef = useRef(false);
  const [showHistory, setShowHistory] = useState(false);
  const [expandedTools, setExpandedTools] = useState<Record<string, boolean>>({});
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState("");
  const [dictationPhase, setDictationPhase] = useState<DictationPhase>("idle");
  const [showSprintConfirm, setShowSprintConfirm] = useState(false);
  const [sprintInstructions, setSprintInstructions] = useState("");
  const [startingSprint, setStartingSprint] = useState(false);

  const scrollRef = useRef<HTMLDivElement>(null);
  const isNearBottomRef = useRef(true);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const sprintInputRef = useRef<HTMLInputElement>(null);
  const inputValRef = useRef(input);
  inputValRef.current = input;
  const dictationRef = useRef<DictationHandle>(null);
  const dictationSessionRef = useRef<LiveDictationSession | null>(null);
  const errorTimerRef = useRef<number | null>(null);
  const fallbackStartMsRef = useRef<number>(Date.now());

  const validThreadProjectId =
    activeThread?.project_id && projects.some((p) => p.id === activeThread.project_id)
      ? activeThread.project_id
      : "";
  const validPropProjectId =
    projectId && projects.some((p) => p.id === projectId) ? projectId : "";
  const effectiveProjectId = validThreadProjectId || validPropProjectId || projects[0]?.id || "";
  const activeProject = projects.find((p) => p.id === effectiveProjectId) || null;
  const messages = activeThread?.messages || [];
  const isRunning = activeThread?.status === "running";
  const idlePlaceholder = activeThread
    ? "Ask a follow-up…"
    : activeProject
    ? `Ask anything about ${activeProject.name}…`
    : "Select a project…";
  const dictationUi = getDictationInputPresentation(dictationPhase, idlePlaceholder);

  const projectHistory = history.filter((h) => !effectiveProjectId || h.project_id === effectiveProjectId);
  const lastAssistantMsg = [...messages].reverse().find((m) => m.role === "assistant");
  const lastUserMsg = [...messages].reverse().find((m) => m.role === "user");

  useEffect(() => {
    if (isRunning) {
      fallbackStartMsRef.current = Date.now();
    }
  }, [isRunning, activeThread?.id, messages.length]);

  useEffect(() => {
    return () => {
      if (errorTimerRef.current !== null) window.clearTimeout(errorTimerRef.current);
    };
  }, []);

  // Reset inline sprint confirmation and scroll stickiness when closing drawer or switching threads
  useEffect(() => {
    setShowSprintConfirm(false);
    setSprintInstructions("");
    setStartingSprint(false);
    isNearBottomRef.current = true;
  }, [open, activeThread?.id]);

  // Focus inline sprint direction input when confirmation bar opens
  useEffect(() => {
    if (showSprintConfirm) {
      const id = window.setTimeout(() => sprintInputRef.current?.focus(), 40);
      return () => window.clearTimeout(id);
    }
  }, [showSprintConfirm]);

  // Escape closes the drawer unless voice dictation or inline sprint confirm handled it first
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        if (e.defaultPrevented) return;
        if (dictationRef.current?.isRecording()) {
          e.preventDefault();
          dictationRef.current.cancel();
          return;
        }
        if (showSprintConfirm && !startingSprint) {
          e.preventDefault();
          setShowSprintConfirm(false);
          setSprintInstructions("");
          return;
        }
        onClose();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose, showSprintConfirm, startingSprint]);

  // Focus input when opened or switching threads
  useEffect(() => {
    if (open && !isRunning) {
      const id = window.setTimeout(() => inputRef.current?.focus(), 70);
      return () => window.clearTimeout(id);
    }
  }, [open, activeThread?.id, isRunning]);

  // Auto-scroll only when the user is already near the bottom
  useEffect(() => {
    if (!open || !isNearBottomRef.current) return;
    const el = scrollRef.current;
    if (el) {
      el.scrollTop = el.scrollHeight;
    }
  }, [open, messages.length, streamingText, liveTools.length, liveStatus?.phase]);

  if (!open) return null;

  function showTransientError(msg: string) {
    if (errorTimerRef.current !== null) {
      window.clearTimeout(errorTimerRef.current);
      errorTimerRef.current = null;
    }
    setError(msg);
    if (msg) {
      errorTimerRef.current = window.setTimeout(() => {
        setError((cur) => (cur === msg ? "" : cur));
        errorTimerRef.current = null;
      }, 4500);
    }
  }

  function startDictationSession() {
    const el = inputRef.current;
    const curVal = el ? el.value : inputValRef.current;
    const start = el?.selectionStart ?? curVal.length;
    const end = el?.selectionEnd ?? start;
    dictationSessionRef.current = createDictationSession(curVal, start, end);
  }

  function handleLiveTranscript(text: string) {
    const prev = inputValRef.current;
    const curSession =
      dictationSessionRef.current ?? createDictationSession(prev, prev.length, prev.length);
    const el = inputRef.current;
    const wasAtLiveEnd =
      !el ||
      document.activeElement !== el ||
      (el.selectionStart === el.selectionEnd &&
        Math.abs((el.selectionStart ?? curSession.lastCursor) - curSession.lastCursor) <= 1);

    const { nextValue, nextSession, nextCursor } = applyLiveSegment(prev, curSession, text);
    dictationSessionRef.current = nextSession;
    inputValRef.current = nextValue;
    setInput(nextValue);

    requestAnimationFrame(() => {
      const target = inputRef.current;
      if (target && wasAtLiveEnd) {
        if (document.activeElement === target) {
          target.setSelectionRange(nextCursor, nextCursor);
        }
        target.scrollTop = target.scrollHeight;
      }
    });
  }

  function handleCommitSegment() {
    if (dictationSessionRef.current) {
      dictationSessionRef.current = commitLiveSegment(dictationSessionRef.current);
    }
  }

  function handleSessionEnd() {
    const session = dictationSessionRef.current;
    dictationSessionRef.current = null;
    requestAnimationFrame(() => {
      const el = inputRef.current;
      if (el && session) {
        el.focus();
        const pos = Math.min(session.lastCursor, el.value.length);
        el.setSelectionRange(pos, pos);
      }
    });
  }

  function handleCancelDictation() {
    const session = dictationSessionRef.current;
    dictationSessionRef.current = null;
    if (!session) return;
    const { nextValue, selStart, selEnd } = revertDictationSession(inputValRef.current, session);
    inputValRef.current = nextValue;
    setInput(nextValue);
    requestAnimationFrame(() => {
      const el = inputRef.current;
      if (el) {
        el.focus();
        el.setSelectionRange(selStart, selEnd);
      }
    });
  }

  async function send(text?: string) {
    if (!text && dictationPhase !== "idle") return;
    const q = (text ?? inputValRef.current).trim();
    if (!q || !effectiveProjectId || sendingRef.current || submitting || isRunning) return;
    if (dictationRef.current?.isRecording()) {
      dictationRef.current.cancel();
    }
    dictationSessionRef.current = null;
    sendingRef.current = true;
    setSubmitting(true);
    setError("");
    setShowHistory(false);
    isNearBottomRef.current = true;
    fallbackStartMsRef.current = Date.now();
    try {
      inputValRef.current = "";
      setInput("");
      await onSubmitQuestion(q, effectiveProjectId, activeThread?.id);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Failed to send question");
      inputValRef.current = q;
      setInput(q);
    } finally {
      sendingRef.current = false;
      setSubmitting(false);
    }
  }

  async function handleStartSprint() {
    if (!activeThread || startingSprintRef.current || startingSprint || isRunning) return;
    startingSprintRef.current = true;
    setStartingSprint(true);
    setError("");
    try {
      await onTurnIntoSprint(activeThread, sprintInstructions.trim() || undefined);
      setShowSprintConfirm(false);
      setSprintInstructions("");
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Failed to start sprint");
    } finally {
      startingSprintRef.current = false;
      setStartingSprint(false);
    }
  }

  async function handleStop(threadId: string) {
    setError("");
    try {
      await onStop(threadId);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Failed to stop Quick Ask");
    }
  }

  async function handleDelete(threadId: string) {
    setError("");
    try {
      await onDeleteThread(threadId);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Failed to delete thread");
    }
  }

  async function copyLastAnswer() {
    if (!lastAssistantMsg?.content) return;
    try {
      await navigator.clipboard.writeText(lastAssistantMsg.content);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    } catch {
      // ignore clipboard errors
    }
  }

  const starters = getStarterQuestions(activeProject);
  const livePhaseLabel = streamingText
    ? "Writing answer…"
    : humanizeAskPhase(liveStatus?.phase);
  const isAnsweringPhase = Boolean(streamingText) || liveStatus?.phase === "answering";

  return (
    <div
      className="fixed inset-0 z-40 flex justify-end bg-black/60 backdrop-blur-[2px] animate-backdrop-fade-in"
      onClick={onClose}
    >
      <div
        className="w-full max-w-xl h-full bg-[#0a0a0d] border-l border-zinc-800/80 shadow-2xl flex flex-col animate-drawer-slide-in"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="flex items-center justify-between gap-2 px-4 py-3 border-b border-zinc-800/80 bg-[#0a0a0d] shrink-0">
          <div className="flex items-center gap-2 min-w-0">
            <MessageSquare className="w-4 h-4 text-zinc-400 shrink-0" />
            <span className="text-sm font-semibold tracking-[-0.01em] text-zinc-100">Quick Ask</span>
            <span className="rounded-md border border-zinc-800/80 bg-[#111114] px-1.5 py-0.5 text-[10px] font-mono text-zinc-500">
              read-only
            </span>
          </div>

          <div className="flex items-center gap-1.5 shrink-0">
            {projects.length > 0 && (
              <select
                value={effectiveProjectId}
                onChange={(e) => {
                  onChangeProject(e.target.value);
                  setShowHistory(false);
                }}
                disabled={isRunning}
                className="rounded-md border border-zinc-800/80 bg-[#111114] px-2 py-1 text-xs text-zinc-300 max-w-[140px] focus:outline-none focus:border-zinc-700 disabled:opacity-50"
                title="Project scope"
              >
                {projects.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </select>
            )}

            <button
              type="button"
              onClick={() => setShowHistory((v) => !v)}
              className={`inline-flex items-center gap-1 rounded-md border px-2 py-1 text-xs transition ${
                showHistory
                  ? "border-zinc-700 bg-zinc-800/90 text-zinc-100"
                  : "border-zinc-800/80 bg-[#111114] text-zinc-400 hover:text-zinc-200 hover:border-zinc-700"
              }`}
              title="Recent Quick Ask threads"
            >
              <History className="w-3.5 h-3.5" />
              {projectHistory.length > 0 && (
                <span className="font-mono text-[10px] tabular-nums">{projectHistory.length}</span>
              )}
            </button>

            <button
              type="button"
              onClick={() => {
                onNewThread();
                setShowHistory(false);
                setError("");
              }}
              className="inline-flex items-center gap-1 rounded-md border border-zinc-800/80 bg-[#111114] px-2 py-1 text-xs text-zinc-400 hover:text-zinc-200 hover:border-zinc-700 transition"
              title="New Quick Ask"
            >
              <Plus className="w-3.5 h-3.5" />
              New
            </button>

            <button
              type="button"
              onClick={onClose}
              className="rounded-md p-1 text-zinc-500 hover:text-zinc-200 hover:bg-zinc-900 transition"
              title="Close (Esc)"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {/* Thread History Switcher */}
        {showHistory && (
          <div className="border-b border-zinc-800/80 bg-[#111114] max-h-64 overflow-y-auto shrink-0">
            <div className="px-4 py-2 text-[10px] font-medium uppercase tracking-wider text-zinc-500 flex items-center justify-between border-b border-zinc-800/60">
              <span>Threads · {activeProject?.name || "All projects"}</span>
              <span className="font-mono tabular-nums">{projectHistory.length}</span>
            </div>
            {projectHistory.length === 0 ? (
              <div className="px-4 py-4 text-xs text-zinc-500">
                No previous questions for {activeProject?.name || "this project"} yet.
              </div>
            ) : (
              <div className="divide-y divide-zinc-800/60">
                {projectHistory.map((item) => {
                  const selected = item.id === activeThread?.id;
                  return (
                    <div
                      key={item.id}
                      className={`flex items-center justify-between gap-2 px-4 py-2.5 text-xs transition group ${
                        selected ? "bg-zinc-800/60 text-zinc-100" : "hover:bg-zinc-900/70 text-zinc-300"
                      }`}
                    >
                      <button
                        type="button"
                        onClick={() => {
                          onSelectThread(item.id);
                          setShowHistory(false);
                        }}
                        className="min-w-0 flex-1 text-left flex items-start gap-2"
                      >
                        <span
                          className={`mt-1.5 w-1.5 h-1.5 rounded-full shrink-0 ${
                            selected ? "bg-zinc-100" : "bg-zinc-700"
                          }`}
                        />
                        <div className="min-w-0 flex-1">
                          <div className="truncate font-medium">{item.title}</div>
                          <div className="flex items-center gap-2 text-[10px] text-zinc-500 mt-0.5">
                            <span>{timeAgo(item.updated_at)}</span>
                            {item.message_count ? (
                              <span>· {Math.max(1, Math.ceil(item.message_count / 2))} turns</span>
                            ) : null}
                          </div>
                        </div>
                      </button>
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          void handleDelete(item.id);
                        }}
                        className="rounded p-1 text-zinc-600 opacity-0 group-hover:opacity-100 hover:text-rose-400 hover:bg-zinc-800 transition"
                        title="Delete thread"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        )}

        {/* Conversation Body */}
        <div
          ref={scrollRef}
          onScroll={() => {
            const el = scrollRef.current;
            if (!el) return;
            isNearBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 96;
          }}
          className="flex-1 overflow-y-auto px-4 py-5 space-y-4"
        >
          {messages.length === 0 && !isRunning ? (
            <div className="py-10 space-y-6">
              <div className="space-y-1.5">
                <p className="text-sm font-medium text-zinc-100 tracking-[-0.01em]">
                  Ask anything about {activeProject?.name || "your project"}
                </p>
                <p className="text-xs text-zinc-500 leading-relaxed">
                  Fast, non-destructive answers from your codebase and live databases, APIs, or tools. Never edits project files, never launches a sprint.
                </p>
              </div>
              <div className="space-y-2">
                {starters.map((suggestion) => (
                  <button
                    key={suggestion}
                    type="button"
                    onClick={() => send(suggestion)}
                    disabled={!effectiveProjectId}
                    className="w-full text-left rounded-xl border border-zinc-800/80 bg-[#111114] hover:bg-zinc-900/90 hover:border-zinc-700 px-3.5 py-2.5 text-xs text-zinc-300 hover:text-zinc-100 transition flex items-center justify-between gap-3 disabled:opacity-40 group"
                  >
                    <span className="leading-relaxed">{suggestion}</span>
                    <ArrowRight className="w-3.5 h-3.5 text-zinc-600 group-hover:text-zinc-300 shrink-0 transition" />
                  </button>
                ))}
              </div>
            </div>
          ) : (
            <>
              {messages.map((m) => {
                if (m.role === "user") {
                  return (
                    <div key={m.id} className="flex justify-end">
                      <div className="max-w-[88%] rounded-xl border border-zinc-800/80 bg-[#16161b] px-3.5 py-2.5 text-[13px] text-zinc-100 leading-relaxed whitespace-pre-wrap">
                        {m.content}
                      </div>
                    </div>
                  );
                }

                const msgTools = m.tools || [];
                const toolsOpen = Boolean(expandedTools[m.id]);
                const durLabel = formatDurationSeconds(m.duration_seconds);
                const hasTrace = msgTools.length > 0;
                const pillLabel = hasTrace
                  ? `Checked ${msgTools.length} ${msgTools.length === 1 ? "source" : "sources"}${
                      durLabel ? ` · ${durLabel}` : ""
                    }`
                  : durLabel
                  ? `Answered in ${durLabel}`
                  : "";

                return (
                  <div key={m.id} className="space-y-2">
                    {pillLabel && (
                      <div>
                        {hasTrace ? (
                          <button
                            type="button"
                            onClick={() =>
                              setExpandedTools((prev) => ({ ...prev, [m.id]: !prev[m.id] }))
                            }
                            className="inline-flex items-center gap-1.5 rounded-full border border-zinc-800/80 bg-[#111114] hover:border-zinc-700 px-2.5 py-1 text-[11px] text-zinc-400 hover:text-zinc-200 transition tabular-nums"
                          >
                            <Check className="w-3 h-3 text-emerald-400/80 shrink-0" />
                            <span>{pillLabel}</span>
                            {toolsOpen ? (
                              <ChevronDown className="w-3 h-3 text-zinc-500" />
                            ) : (
                              <ChevronRight className="w-3 h-3 text-zinc-500" />
                            )}
                          </button>
                        ) : (
                          <span className="inline-flex items-center gap-1.5 rounded-full border border-zinc-800/70 bg-[#111114]/70 px-2.5 py-1 text-[11px] text-zinc-500 tabular-nums">
                            <Check className="w-3 h-3 text-emerald-400/70 shrink-0" />
                            <span>{pillLabel}</span>
                          </span>
                        )}

                        {hasTrace && toolsOpen && (
                          <div className="mt-2 rounded-lg border border-zinc-800/80 bg-[#0d0d10] px-3 py-2 space-y-1.5">
                            {msgTools.map((t, idx) => {
                              const stepDur = formatDurationSeconds(t.duration_seconds);
                              return (
                                <div
                                  key={idx}
                                  className="flex items-center justify-between gap-2 text-[11px] text-zinc-400"
                                >
                                  <span className="inline-flex items-center gap-2 min-w-0">
                                    <Check className="w-3 h-3 text-emerald-400/75 shrink-0" />
                                    <span className="truncate">{humanizeTool(t)}</span>
                                  </span>
                                  {stepDur && (
                                    <span className="font-mono text-[10px] text-zinc-500 tabular-nums shrink-0">
                                      {stepDur}
                                    </span>
                                  )}
                                </div>
                              );
                            })}
                          </div>
                        )}
                      </div>
                    )}

                    <div className="rounded-xl border border-zinc-800/80 bg-[#111114] px-4 py-3.5">
                      <MarkdownView content={m.content} />
                    </div>
                  </div>
                );
              })}

              {/* Live Transparent Progress Feed + Streaming Answer */}
              {isRunning && (
                <div className="space-y-2.5">
                  <div className="rounded-xl border border-zinc-800/80 bg-[#111114] overflow-hidden">
                    <div className="flex items-center justify-between gap-2 px-3.5 py-2.5">
                      <div className="flex items-center gap-2 min-w-0">
                        <Loader2 className="w-3.5 h-3.5 animate-spin text-zinc-200 shrink-0" />
                        <span className="text-xs font-medium text-zinc-200 truncate">
                          {livePhaseLabel}
                        </span>
                      </div>
                      <ElapsedClock
                        startedAt={liveStatus?.started_at}
                        fallbackStartMs={fallbackStartMsRef.current}
                      />
                    </div>

                    <div className="border-t border-zinc-800/70 bg-[#0d0d10]/80 px-3.5 py-2 space-y-1.5">
                      {liveTools.length === 0 && !isAnsweringPhase ? (
                        <div className="flex items-center gap-2 text-[11px] text-zinc-300">
                          <Loader2 className="w-3 h-3 animate-spin text-zinc-400 shrink-0" />
                          <span>Inspecting {activeProject?.name || "project"} context…</span>
                        </div>
                      ) : (
                        <>
                          {liveTools.map((t, idx) => {
                            const isLast = idx === liveTools.length - 1;
                            const stepDone =
                              isAnsweringPhase || t.state === "DONE" || !isLast;
                            const stepDur = formatDurationSeconds(t.duration_seconds);
                            return (
                              <div
                                key={`${t.name}-${idx}`}
                                className="flex items-center justify-between gap-2 text-[11px]"
                              >
                                <span
                                  className={`inline-flex items-center gap-2 min-w-0 ${
                                    stepDone ? "text-zinc-400" : "text-zinc-200"
                                  }`}
                                >
                                  {stepDone ? (
                                    <Check className="w-3 h-3 text-emerald-400/80 shrink-0" />
                                  ) : (
                                    <Loader2 className="w-3 h-3 animate-spin text-zinc-300 shrink-0" />
                                  )}
                                  <span className="truncate">{humanizeTool(t)}</span>
                                </span>
                                {stepDur && (
                                  <span className="font-mono text-[10px] text-zinc-500 tabular-nums shrink-0">
                                    {stepDur}
                                  </span>
                                )}
                              </div>
                            );
                          })}
                          {isAnsweringPhase && (
                            <div className="flex items-center gap-2 text-[11px] text-zinc-200">
                              <Loader2 className="w-3 h-3 animate-spin text-zinc-300 shrink-0" />
                              <span>Writing answer…</span>
                            </div>
                          )}
                        </>
                      )}
                    </div>
                  </div>

                  {streamingText ? (
                    <div className="rounded-xl border border-zinc-800/80 bg-[#111114] px-4 py-3.5">
                      <MarkdownView content={streamingText} />
                    </div>
                  ) : null}
                </div>
              )}
            </>
          )}

          {/* Error banner — always visible regardless of message count */}
          {(activeThread?.status === "error" && activeThread.error) || error ? (
            <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2.5 text-xs text-rose-200 flex items-center justify-between gap-2">
              <span className="min-w-0 break-words">{error || activeThread?.error}</span>
              {lastUserMsg && !isRunning && (
                <button
                  type="button"
                  onClick={() => send(lastUserMsg.content)}
                  className="inline-flex items-center gap-1 rounded border border-rose-400/30 bg-rose-500/15 px-2 py-1 text-[11px] font-medium text-rose-100 hover:bg-rose-500/25 shrink-0"
                >
                  <RotateCcw className="w-3 h-3" /> Retry
                </button>
              )}
            </div>
          ) : null}
        </div>

        {/* Footer: Actions + Voice-Enabled Follow-up Input */}
        <div className="border-t border-zinc-800/80 bg-[#0a0a0d] p-3 space-y-2.5 shrink-0">
          {activeThread && messages.length > 0 && (
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-1">
                {lastAssistantMsg && (
                  <button
                    type="button"
                    onClick={copyLastAnswer}
                    className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] text-zinc-400 hover:text-zinc-100 hover:bg-zinc-900 transition"
                  >
                    {copied ? <Check className="w-3 h-3 text-emerald-400" /> : <Copy className="w-3 h-3" />}
                    {copied ? "Copied" : "Copy"}
                  </button>
                )}
                {lastUserMsg && (
                  <button
                    type="button"
                    onClick={() => send(lastUserMsg.content)}
                    disabled={isRunning || submitting}
                    className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] text-zinc-400 hover:text-zinc-100 hover:bg-zinc-900 disabled:opacity-40 transition"
                    title="Re-run the last question"
                  >
                    <RefreshCw className="w-3 h-3" />
                    Regenerate
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => void handleDelete(activeThread.id)}
                  className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] text-zinc-500 hover:text-rose-400 hover:bg-zinc-900 transition"
                >
                  <Trash2 className="w-3 h-3" />
                  Delete
                </button>
              </div>

              <button
                type="button"
                onClick={() => {
                  if (dictationRef.current?.isRecording()) {
                    dictationRef.current.cancel();
                  }
                  setError("");
                  setShowSprintConfirm((v) => {
                    if (v) setSprintInstructions("");
                    return !v;
                  });
                }}
                disabled={isRunning || startingSprint || dictationUi.isLocked}
                className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-xs font-medium disabled:opacity-40 transition ${
                  showSprintConfirm
                    ? "border-zinc-600 bg-zinc-800/90 text-white"
                    : "border-zinc-800 bg-[#111114] text-zinc-200 hover:bg-zinc-900 hover:border-zinc-700 hover:text-white"
                }`}
                title="Start a sprint directly with the full Q&A context"
              >
                Turn into sprint
                <ArrowRight className="w-3 h-3" />
              </button>
            </div>
          )}

          {showSprintConfirm && activeThread && (
            <div
              data-quick-ask-sprint-bar="true"
              className="rounded-xl border border-zinc-700/90 bg-[#111114] p-2.5 space-y-2"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="inline-flex items-center gap-1.5 rounded-full border border-emerald-500/25 bg-emerald-500/10 px-2 py-0.5 text-[11px] font-medium text-emerald-300">
                  <Check className="w-3 h-3 shrink-0" />
                  Full Q&A context attached
                </span>
                <span className="text-[10px] text-zinc-500">
                  Launches sprint directly
                </span>
              </div>

              <div className="flex items-center gap-1.5">
                <input
                  ref={sprintInputRef}
                  type="text"
                  value={sprintInstructions}
                  disabled={startingSprint}
                  onChange={(e) => setSprintInstructions(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      handleStartSprint();
                    } else if (e.key === "Escape") {
                      e.preventDefault();
                      e.stopPropagation();
                      if (!startingSprint) {
                        setShowSprintConfirm(false);
                        setSprintInstructions("");
                      }
                    }
                  }}
                  placeholder="Add extra direction (optional) — or press Enter to start sprint"
                  className="flex-1 min-w-0 rounded-lg border border-zinc-800 bg-[#0a0a0d] px-2.5 py-1.5 text-xs text-zinc-100 placeholder-zinc-500 focus:outline-none focus:border-zinc-600 disabled:opacity-50"
                />
                <button
                  type="button"
                  onClick={() => {
                    setShowSprintConfirm(false);
                    setSprintInstructions("");
                  }}
                  disabled={startingSprint}
                  className="rounded-md border border-zinc-800 bg-zinc-900/90 px-2.5 py-1.5 text-xs font-medium text-zinc-400 hover:text-zinc-200 hover:border-zinc-700 disabled:opacity-40 transition shrink-0"
                >
                  Cancel
                </button>
                <button
                  type="button"
                  onClick={handleStartSprint}
                  disabled={startingSprint || isRunning}
                  data-quick-ask-start-sprint="true"
                  className="inline-flex items-center gap-1.5 rounded-md bg-zinc-100 px-3 py-1.5 text-xs font-medium text-zinc-950 hover:bg-white disabled:opacity-40 disabled:cursor-not-allowed transition shrink-0"
                >
                  {startingSprint ? (
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  ) : (
                    <ArrowUp className="w-3.5 h-3.5" />
                  )}
                  Start sprint
                </button>
              </div>
            </div>
          )}

          <div
            data-dictation-phase={dictationPhase}
            data-dictation-locked={dictationUi.isLocked ? "true" : undefined}
            className={`relative rounded-xl border transition-all duration-200 ${
              dictationPhase === "recording"
                ? "border-rose-500/45 bg-zinc-900/60 ring-1 ring-rose-500/20 shadow-[0_0_24px_-12px_rgba(244,63,94,0.45)]"
                : dictationPhase === "transcribing"
                ? "border-rose-400/35 bg-zinc-900/60 ring-1 ring-rose-400/15"
                : "border-zinc-800/80 bg-[#111114] focus-within:border-zinc-700"
            }`}
          >
            <div className="px-3 pt-2.5 pb-1.5">
              <textarea
                ref={inputRef}
                value={input}
                readOnly={dictationUi.isLocked}
                aria-readonly={dictationUi.isLocked || undefined}
                onChange={(e) => {
                  if (dictationUi.isLocked) return;
                  const nextVal = e.target.value;
                  inputValRef.current = nextVal;
                  setInput(nextVal);
                }}
                onKeyDown={(e) => {
                  if (e.altKey && e.code === "Space") {
                    e.preventDefault();
                    dictationRef.current?.toggle();
                    return;
                  }
                  if (e.key === "Escape" && dictationRef.current?.isRecording()) {
                    e.preventDefault();
                    e.stopPropagation();
                    dictationRef.current.cancel();
                    return;
                  }
                  if (dictationUi.isLocked) {
                    return;
                  }
                  if (e.key === "Enter" && !e.shiftKey) {
                    e.preventDefault();
                    send();
                  }
                }}
                rows={2}
                disabled={!effectiveProjectId}
                placeholder={dictationUi.placeholder}
                aria-busy={dictationUi.isTranscribing || undefined}
                data-dictation-phase={dictationPhase}
                data-dictation-locked={dictationUi.isLocked ? "true" : undefined}
                className={`w-full resize-none bg-transparent text-[13px] focus:outline-none leading-relaxed max-h-32 transition-colors ${
                  dictationUi.isLocked
                    ? "text-zinc-500 placeholder-zinc-600 cursor-not-allowed opacity-70"
                    : "text-zinc-100 placeholder-zinc-500"
                }`}
              />
            </div>

            <div
              className={`flex items-center justify-between gap-2 border-t bg-[#0d0d10] px-2.5 py-1.5 rounded-b-xl transition-colors ${
                dictationUi.isActive ? "border-rose-500/20" : "border-zinc-800/70"
              }`}
            >
              <div className="flex items-center gap-2">
                <DictationButton
                  ref={dictationRef}
                  onBeforeStart={startDictationSession}
                  onLiveTranscript={handleLiveTranscript}
                  onCommitSegment={handleCommitSegment}
                  onSessionEnd={handleSessionEnd}
                  onCancel={handleCancelDictation}
                  onPhaseChange={setDictationPhase}
                  onError={showTransientError}
                  disabled={submitting || isRunning || !effectiveProjectId}
                />
                <span className="text-[10px] text-zinc-600 hidden sm:inline">
                  Enter to ask · ⌥Space dictate
                </span>
              </div>

              {isRunning && activeThread ? (
                <button
                  type="button"
                  onClick={() => void handleStop(activeThread.id)}
                  className="inline-flex items-center gap-1.5 rounded-md border border-zinc-700 bg-zinc-900 px-2.5 py-1 text-xs font-medium text-zinc-200 hover:text-white hover:bg-zinc-800 transition shrink-0"
                  title="Stop"
                >
                  <Square className="w-3 h-3 fill-current" />
                  Stop
                </button>
              ) : (
                <button
                  type="button"
                  onClick={() => send()}
                  disabled={!input.trim() || !effectiveProjectId || submitting || dictationUi.isLocked}
                  className="inline-flex items-center gap-1 rounded-md bg-zinc-100 px-2.5 py-1 text-xs font-medium text-zinc-950 hover:bg-white disabled:opacity-35 disabled:cursor-not-allowed transition shrink-0"
                  title="Send (Enter)"
                >
                  {submitting ? (
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  ) : (
                    <ArrowUp className="w-3.5 h-3.5" />
                  )}
                  Ask
                </button>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
