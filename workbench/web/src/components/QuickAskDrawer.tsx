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
  RotateCcw,
  Square,
  Trash2,
  X,
} from "lucide-react";
import type { AskThread, AskTool, Project } from "../types";
import { MarkdownView } from "./MarkdownView";
import { timeAgo } from "./StatusBadge";

interface Props {
  open: boolean;
  projects: Project[];
  projectId: string;
  activeThread: AskThread | null;
  history: AskThread[];
  streamingText: string;
  liveTools: AskTool[];
  onClose: () => void;
  onChangeProject: (projectId: string) => void;
  onSelectThread: (threadId: string) => void;
  onNewThread: () => void;
  onSubmitQuestion: (question: string, projectId: string, threadId?: string) => Promise<void>;
  onStop: (threadId: string) => Promise<void>;
  onDeleteThread: (threadId: string) => Promise<void>;
  onTurnIntoSprint: (thread: AskThread) => void;
}

function summarizeTool(t: AskTool): string {
  const name = (t.name || "tool").toLowerCase();
  const params = t.parameters || {};
  const pathVal = String(params.Path || params.path || params.file_path || params.DirectoryPath || "");
  const base = pathVal ? pathVal.split("/").pop() || pathVal : "";
  const cmd = String(params.CommandLine || params.command || "");
  const query = String(params.Query || params.pattern || "");

  if (name.includes("read") || name.includes("view")) {
    return base ? `Read ${base}` : "Read file";
  }
  if (name.includes("grep") || name.includes("search") || name.includes("find") || name.includes("glob")) {
    return query ? `Searched "${query.slice(0, 32)}"` : "Searched codebase";
  }
  if (name.includes("command") || name.includes("bash") || name.includes("shell") || name.includes("exec")) {
    const first = cmd.trim().split(/\s+/)[0] || "";
    return first ? `Ran ${first}` : "Ran read-only command";
  }
  return t.name;
}

export function QuickAskDrawer({
  open,
  projects,
  projectId,
  activeThread,
  history,
  streamingText,
  liveTools,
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
  const [showHistory, setShowHistory] = useState(false);
  const [expandedTools, setExpandedTools] = useState<Record<string, boolean>>({});
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState("");

  const scrollRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);

  const effectiveProjectId = activeThread?.project_id || projectId || projects[0]?.id || "";
  const activeProject = projects.find((p) => p.id === effectiveProjectId) || null;
  const messages = activeThread?.messages || [];
  const isRunning = activeThread?.status === "running";

  const projectHistory = history.filter((h) => !effectiveProjectId || h.project_id === effectiveProjectId);
  const lastAssistantMsg = [...messages].reverse().find((m) => m.role === "assistant");
  const lastUserMsg = [...messages].reverse().find((m) => m.role === "user");

  // Escape closes the drawer
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  // Focus input when opened or switching to new thread
  useEffect(() => {
    if (open && !isRunning) {
      const id = setTimeout(() => inputRef.current?.focus(), 60);
      return () => clearTimeout(id);
    }
  }, [open, activeThread?.id, isRunning]);

  // Smooth auto-scroll on new messages or streaming deltas
  useEffect(() => {
    if (!open) return;
    const el = scrollRef.current;
    if (el) {
      el.scrollTop = el.scrollHeight;
    }
  }, [open, messages.length, streamingText, liveTools.length]);

  if (!open) return null;

  async function send(text?: string) {
    const q = (text ?? input).trim();
    if (!q || !effectiveProjectId || submitting || isRunning) return;
    setSubmitting(true);
    setError("");
    setShowHistory(false);
    try {
      setInput("");
      await onSubmitQuestion(q, effectiveProjectId, activeThread?.id);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Failed to send question");
      setInput(q);
    } finally {
      setSubmitting(false);
    }
  }

  async function copyLastAnswer() {
    if (!lastAssistantMsg?.content) return;
    try {
      await navigator.clipboard.writeText(lastAssistantMsg.content);
      setCopied(true);
      setTimeout(() => setCopied(false), 1600);
    } catch {
      // ignore clipboard errors
    }
  }

  const latestLiveTool = liveTools[liveTools.length - 1];

  return (
    <div
      className="fixed inset-0 z-40 flex justify-end bg-black/55 backdrop-blur-[1px]"
      onClick={onClose}
    >
      <div
        className="w-full max-w-xl h-full bg-[#0e0e11] border-l border-zinc-800/90 shadow-2xl flex flex-col"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="flex items-center justify-between gap-2 px-4 py-3 border-b border-zinc-800/80 bg-[#0c0c0f] shrink-0">
          <div className="flex items-center gap-2 min-w-0">
            <MessageSquare className="w-4 h-4 text-zinc-400 shrink-0" />
            <span className="text-sm font-semibold tracking-[-0.01em] text-zinc-100">Quick Ask</span>
            <span className="rounded border border-zinc-800 bg-zinc-900/80 px-1.5 py-0.5 text-[10px] font-mono text-zinc-500">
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
                className="rounded-md border border-zinc-800 bg-zinc-900 px-2 py-1 text-xs text-zinc-300 max-w-[140px] focus:outline-none focus:border-zinc-700 disabled:opacity-50"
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
                  ? "border-zinc-700 bg-zinc-800 text-zinc-100"
                  : "border-zinc-800 bg-zinc-900 text-zinc-400 hover:text-zinc-200 hover:border-zinc-700"
              }`}
              title="Recent Quick Ask history"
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
              className="inline-flex items-center gap-1 rounded-md border border-zinc-800 bg-zinc-900 px-2 py-1 text-xs text-zinc-400 hover:text-zinc-200 hover:border-zinc-700 transition"
              title="New Quick Ask"
            >
              <Plus className="w-3.5 h-3.5" />
              New
            </button>

            <button
              type="button"
              onClick={onClose}
              className="rounded-md p-1 text-zinc-500 hover:text-zinc-200 hover:bg-zinc-800/80 transition"
              title="Close (Esc)"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {/* Collapsible Recent History Panel */}
        {showHistory && (
          <div className="border-b border-zinc-800/80 bg-[#111115] max-h-60 overflow-y-auto shrink-0">
            <div className="px-4 py-2 text-[10px] font-semibold uppercase tracking-wider text-zinc-500 flex items-center justify-between">
              <span>Recent Q&A · {activeProject?.name || "All projects"}</span>
              <span>{projectHistory.length} saved</span>
            </div>
            {projectHistory.length === 0 ? (
              <div className="px-4 pb-4 text-xs text-zinc-500">
                No previous questions for {activeProject?.name || "this project"} yet.
              </div>
            ) : (
              <div className="divide-y divide-zinc-800/60">
                {projectHistory.map((item) => {
                  const selected = item.id === activeThread?.id;
                  return (
                    <div
                      key={item.id}
                      className={`flex items-center justify-between gap-2 px-4 py-2 text-xs transition group ${
                        selected ? "bg-zinc-800/70 text-zinc-100" : "hover:bg-zinc-900/80 text-zinc-300"
                      }`}
                    >
                      <button
                        type="button"
                        onClick={() => {
                          onSelectThread(item.id);
                          setShowHistory(false);
                        }}
                        className="min-w-0 flex-1 text-left"
                      >
                        <div className="truncate font-medium">{item.title}</div>
                        <div className="flex items-center gap-2 text-[10px] text-zinc-500 mt-0.5">
                          <span>{timeAgo(item.updated_at)}</span>
                          {item.message_count ? (
                            <span>· {Math.max(1, Math.ceil(item.message_count / 2))} turns</span>
                          ) : null}
                        </div>
                      </button>
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          onDeleteThread(item.id);
                        }}
                        className="rounded p-1 text-zinc-600 opacity-0 group-hover:opacity-100 hover:text-rose-400 hover:bg-zinc-800 transition"
                        title="Delete Q&A"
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
        <div ref={scrollRef} className="flex-1 overflow-y-auto px-4 py-4 space-y-4">
          {messages.length === 0 && !isRunning ? (
            <div className="py-10 space-y-5">
              <div className="space-y-1.5">
                <p className="text-sm font-medium text-zinc-200">
                  Ask anything about {activeProject?.name || "your project"}
                </p>
                <p className="text-xs text-zinc-500 leading-relaxed">
                  Instant read-only answers from the codebase and configured read-only tools — never edits files, never opens PRs, and stays out of your Activity feed.
                </p>
              </div>
              <div className="space-y-1.5">
                {[
                  `How does ${activeProject?.name || "this project"} work at a high level?`,
                  "What changed recently and what are the main components?",
                  "Check live status or key metrics using read-only tools",
                ].map((suggestion) => (
                  <button
                    key={suggestion}
                    type="button"
                    onClick={() => send(suggestion)}
                    disabled={!effectiveProjectId}
                    className="w-full text-left rounded-lg border border-zinc-800/80 bg-[#121216] hover:bg-zinc-900 hover:border-zinc-700 px-3 py-2 text-xs text-zinc-300 transition flex items-center justify-between gap-2 disabled:opacity-40"
                  >
                    <span>{suggestion}</span>
                    <ArrowRight className="w-3 h-3 text-zinc-600 shrink-0" />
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
                      <div className="max-w-[88%] rounded-xl border border-zinc-800/90 bg-zinc-900/90 px-3.5 py-2.5 text-[13px] text-zinc-100 leading-relaxed whitespace-pre-wrap">
                        {m.content}
                      </div>
                    </div>
                  );
                }

                const msgTools = m.tools || [];
                const toolsOpen = Boolean(expandedTools[m.id]);

                return (
                  <div key={m.id} className="space-y-2">
                    {msgTools.length > 0 && (
                      <div>
                        <button
                          type="button"
                          onClick={() =>
                            setExpandedTools((prev) => ({ ...prev, [m.id]: !prev[m.id] }))
                          }
                          className="inline-flex items-center gap-1 text-[11px] text-zinc-500 hover:text-zinc-300 transition"
                        >
                          {toolsOpen ? (
                            <ChevronDown className="w-3 h-3" />
                          ) : (
                            <ChevronRight className="w-3 h-3" />
                          )}
                          Checked {msgTools.length} {msgTools.length === 1 ? "source" : "sources"}
                        </button>
                        {toolsOpen && (
                          <div className="mt-1.5 flex flex-wrap gap-1.5">
                            {msgTools.map((t, idx) => (
                              <span
                                key={idx}
                                className="rounded border border-zinc-800/80 bg-zinc-950 px-2 py-0.5 text-[10px] font-mono text-zinc-400"
                              >
                                {summarizeTool(t)}
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    )}
                    <div className="rounded-xl border border-zinc-800/70 bg-[#121216] px-4 py-3.5">
                      <MarkdownView content={m.content} />
                    </div>
                  </div>
                );
              })}

              {/* Live Streaming Turn */}
              {isRunning && (
                <div className="space-y-2">
                  <div className="flex items-center gap-2 text-[11px] text-zinc-400">
                    <Loader2 className="w-3 h-3 animate-spin text-emerald-400 shrink-0" />
                    <span className="truncate">
                      {latestLiveTool ? `${summarizeTool(latestLiveTool)}…` : "Inspecting project (read-only)…"}
                    </span>
                  </div>
                  {streamingText ? (
                    <div className="rounded-xl border border-zinc-800/80 bg-[#121216] px-4 py-3.5">
                      <MarkdownView content={streamingText} />
                    </div>
                  ) : null}
                </div>
              )}

              {/* Error banner */}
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
            </>
          )}
        </div>

        {/* Footer: Actions + Follow-up Input */}
        <div className="border-t border-zinc-800/80 bg-[#0c0c0f] p-3 space-y-2.5 shrink-0">
          {activeThread && messages.length > 0 && (
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-1.5">
                {lastAssistantMsg && (
                  <button
                    type="button"
                    onClick={copyLastAnswer}
                    className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] text-zinc-500 hover:text-zinc-200 hover:bg-zinc-900 transition"
                  >
                    {copied ? <Check className="w-3 h-3 text-emerald-400" /> : <Copy className="w-3 h-3" />}
                    {copied ? "Copied" : "Copy"}
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => onDeleteThread(activeThread.id)}
                  className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] text-zinc-500 hover:text-rose-400 hover:bg-zinc-900 transition"
                >
                  <Trash2 className="w-3 h-3" /> Delete
                </button>
              </div>

              <button
                type="button"
                onClick={() => onTurnIntoSprint(activeThread)}
                disabled={isRunning}
                className="inline-flex items-center gap-1.5 rounded-md border border-zinc-700/90 bg-zinc-900 px-2.5 py-1 text-xs font-medium text-zinc-200 hover:bg-zinc-800 hover:text-white disabled:opacity-40 transition"
                title="Pre-fill a real sprint from this Q&A thread"
              >
                Turn into sprint
                <ArrowRight className="w-3 h-3" />
              </button>
            </div>
          )}

          <div className="flex items-end gap-2 rounded-xl border border-zinc-800 bg-[#111114] px-3 py-2 focus-within:border-zinc-700 transition">
            <textarea
              ref={inputRef}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  send();
                }
              }}
              rows={2}
              disabled={!effectiveProjectId}
              placeholder={
                activeThread
                  ? "Ask a follow-up…"
                  : activeProject
                  ? `Ask anything about ${activeProject.name}…`
                  : "Select a project…"
              }
              className="flex-1 resize-none bg-transparent text-xs text-zinc-100 placeholder-zinc-500 focus:outline-none leading-relaxed max-h-32"
            />
            {isRunning && activeThread ? (
              <button
                type="button"
                onClick={() => onStop(activeThread.id)}
                className="inline-flex items-center justify-center rounded-lg border border-zinc-700 bg-zinc-900 p-2 text-zinc-300 hover:text-white hover:bg-zinc-800 transition shrink-0"
                title="Stop"
              >
                <Square className="w-3.5 h-3.5 fill-current" />
              </button>
            ) : (
              <button
                type="button"
                onClick={() => send()}
                disabled={!input.trim() || !effectiveProjectId || submitting}
                className="inline-flex items-center justify-center rounded-lg bg-zinc-100 p-2 text-zinc-950 hover:bg-white disabled:opacity-35 disabled:cursor-not-allowed transition shrink-0"
                title="Send (Enter)"
              >
                {submitting ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <ArrowUp className="w-3.5 h-3.5" />}
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
