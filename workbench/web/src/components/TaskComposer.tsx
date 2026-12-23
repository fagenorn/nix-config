import { useEffect, useRef, useState } from "react";
import { ArrowUp, ImagePlus, Loader2, MessageSquare, Paperclip, SlidersHorizontal, X } from "lucide-react";
import { api } from "../api";
import {
  adjustSessionForUserEdit,
  applyLiveSegment,
  commitLiveSegment,
  createDictationSession,
  type DictationPhase,
  getDictationInputPresentation,
  type LiveDictationSession,
  revertDictationSession,
} from "../audio/voiceCapture";
import type { Attachment, BackendStatus, Project, Settings, Task } from "../types";
import { DictationButton, type DictationHandle } from "./DictationButton";

const QUESTION_PREFIX_RE =
  /^(?:how\s+many|show\s+me|tell\s+me|how|what|who|where|when|why|is|are|does|did|explain|list)(?:'s)?(?:\s|$)/i;

const ACTION_MUTATION_RE =
  /\b(?:fix|add|build|implement|change|update|create|remove|delete|refactor|redesign|deploy|ship|migrate|make\s+it)\b/i;

/**
 * Deterministic read-only question detector for smart composer routing.
 * Returns true when the prompt clearly asks a read-only question and does NOT
 * request code modifications or deployments.
 */
export function looksLikeQuestion(text: string): boolean {
  const trimmed = (text || "").trim();
  if (!trimmed) return false;
  if (ACTION_MUTATION_RE.test(trimmed)) return false;
  return trimmed.endsWith("?") || QUESTION_PREFIX_RE.test(trimmed);
}

export interface ComposerDraft {
  text: string;
  projectId?: string;
  nonce: number;
}

interface Props {
  projects: Project[];
  selectedProjectId: string | null;
  backends: BackendStatus[];
  settings: Settings;
  draft?: ComposerDraft | null;
  onCreated: (taskId: string, mode: Task["mode"]) => void;
  onQuickAsk: (opts: { projectId: string; question: string; backend: string; model: string }) => void;
}

export function TaskComposer({
  projects,
  selectedProjectId,
  backends,
  settings,
  draft,
  onCreated,
  onQuickAsk,
}: Props) {
  const [projectId, setProjectId] = useState<string>(selectedProjectId || projects[0]?.id || "");
  const effectiveProjectId = selectedProjectId || projectId || projects[0]?.id || "";
  const activeProject = projects.find((p) => p.id === effectiveProjectId);

  const [prompt, setPrompt] = useState("");
  const [overrideBackend, setOverrideBackend] = useState<string | null>(null);
  const [overrideModel, setOverrideModel] = useState<string | null>(null);
  const [showModelPicker, setShowModelPicker] = useState(false);
  const [attachments, setAttachments] = useState<Attachment[]>([]);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const [dictationPhase, setDictationPhase] = useState<DictationPhase>("idle");
  const fileRef = useRef<HTMLInputElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const dictationRef = useRef<DictationHandle>(null);
  const dictationSessionRef = useRef<LiveDictationSession | null>(null);
  const promptRef = useRef(prompt);
  promptRef.current = prompt;
  const errorTimerRef = useRef<number | null>(null);

  useEffect(() => {
    if (!draft) return;
    if (draft.projectId && !selectedProjectId) {
      setProjectId(draft.projectId);
    }
    setPrompt(draft.text);
    const id = setTimeout(() => {
      const el = textareaRef.current;
      if (el) {
        el.focus();
        el.setSelectionRange(el.value.length, el.value.length);
      }
    }, 50);
    return () => clearTimeout(id);
  }, [draft, selectedProjectId]);

  useEffect(() => {
    return () => {
      if (errorTimerRef.current !== null) window.clearTimeout(errorTimerRef.current);
    };
  }, []);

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
    const el = textareaRef.current;
    const curVal = el ? el.value : promptRef.current;
    const start = el?.selectionStart ?? curVal.length;
    const end = el?.selectionEnd ?? start;
    dictationSessionRef.current = createDictationSession(curVal, start, end);
  }

  function handleLiveTranscript(text: string) {
    const prev = promptRef.current;
    const curSession =
      dictationSessionRef.current ?? createDictationSession(prev, prev.length, prev.length);
    const el = textareaRef.current;
    const wasAtLiveEnd =
      !el ||
      document.activeElement !== el ||
      (el.selectionStart === el.selectionEnd &&
        Math.abs((el.selectionStart ?? curSession.lastCursor) - curSession.lastCursor) <= 1);

    const { nextValue, nextSession, nextCursor } = applyLiveSegment(prev, curSession, text);
    dictationSessionRef.current = nextSession;
    promptRef.current = nextValue;
    setPrompt(nextValue);

    requestAnimationFrame(() => {
      const target = textareaRef.current;
      if (target && wasAtLiveEnd && document.activeElement === target) {
        target.setSelectionRange(nextCursor, nextCursor);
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
      const el = textareaRef.current;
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
    const { nextValue, selStart, selEnd } = revertDictationSession(promptRef.current, session);
    promptRef.current = nextValue;
    setPrompt(nextValue);
    requestAnimationFrame(() => {
      const el = textareaRef.current;
      if (el) {
        el.focus();
        el.setSelectionRange(selStart, selEnd);
      }
    });
  }

  const defaultBackend = activeProject?.default_backend || settings.default_backend || "agy";
  const defaultModel = activeProject?.default_model || settings.default_model || "";
  const backend = overrideBackend ?? defaultBackend;
  const model = overrideModel ?? (overrideBackend ? "" : defaultModel);

  const activeBackendObj = backends.find((b) => b.id === backend) || backends[0];
  const models = activeBackendObj?.models || [];
  const activeModelLabel = models.find((m) => m.id === model)?.label || model;
  const hasCustomOverride = overrideBackend !== null || overrideModel !== null;
  const questionDetected = attachments.length === 0 && looksLikeQuestion(prompt);

  async function handleFiles(files: FileList | File[]) {
    for (const file of Array.from(files)) {
      if (file.size > 15 * 1024 * 1024) {
        setError(`File ${file.name} is over 15 MB`);
        continue;
      }
      const reader = new FileReader();
      reader.onload = async () => {
        try {
          const res = await api.uploadAttachment(file.name, file.type || "image/png", String(reader.result));
          setAttachments((prev) => [...prev, res.attachment]);
        } catch (e: unknown) {
          setError(e instanceof Error ? e.message : "Upload failed");
        }
      };
      reader.readAsDataURL(file);
    }
  }

  async function submit() {
    if (!prompt.trim() || !effectiveProjectId || submitting) return;
    setSubmitting(true);
    setError("");
    try {
      const res = await api.createTask({
        project_id: effectiveProjectId,
        prompt: prompt.trim(),
        mode: "ship",
        backend,
        model,
        attachment_ids: attachments.map((a) => a.id),
      });
      setPrompt("");
      setAttachments([]);
      onCreated(res.task.id, "ship");
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Failed to start task");
    } finally {
      setSubmitting(false);
    }
  }

  function triggerAsk() {
    if (!effectiveProjectId || submitting) return;
    const q = prompt.trim();
    if (q) setPrompt("");
    setError("");
    onQuickAsk({ projectId: effectiveProjectId, question: q, backend, model });
  }

  const idlePlaceholder = activeProject
    ? `Ask a question or describe what to build in ${activeProject.name}…`
    : "Select or add a project to begin…";
  const dictationUi = getDictationInputPresentation(dictationPhase, idlePlaceholder);

  return (
    <div
      data-dictation-phase={dictationPhase}
      className={`relative rounded-xl border transition-all duration-200 ${
        dictationPhase === "recording"
          ? "border-rose-500/45 bg-[#151115] ring-1 ring-rose-500/20 focus-within:border-rose-400/65 shadow-[0_0_24px_-12px_rgba(244,63,94,0.45)]"
          : dictationPhase === "transcribing"
          ? "border-rose-400/35 bg-[#131115] ring-1 ring-rose-400/15 focus-within:border-rose-400/50"
          : "border-zinc-800/90 bg-[#111114] focus-within:border-zinc-700"
      }`}
      onDragOver={(e) => e.preventDefault()}
      onDrop={(e) => {
        e.preventDefault();
        if (e.dataTransfer.files?.length) handleFiles(e.dataTransfer.files);
      }}
    >
      {dictationUi.isActive && (
        <div
          aria-hidden="true"
          className={`pointer-events-none absolute inset-x-0 top-0 h-[2px] rounded-t-xl animate-pulse ${
            dictationUi.isRecording
              ? "bg-gradient-to-r from-rose-500/20 via-rose-400/80 to-rose-500/20"
              : "bg-gradient-to-r from-zinc-600/20 via-rose-300/65 to-zinc-600/20"
          }`}
        />
      )}
      <div className="p-3.5 pb-2">
        <textarea
          ref={textareaRef}
          value={prompt}
          onChange={(e) => {
            const nextVal = e.target.value;
            if (dictationSessionRef.current) {
              dictationSessionRef.current = adjustSessionForUserEdit(
                promptRef.current,
                nextVal,
                dictationSessionRef.current
              );
            }
            promptRef.current = nextVal;
            setPrompt(nextVal);
          }}
          onPaste={(e) => {
            const imgs = Array.from(e.clipboardData.items)
              .filter((i) => i.kind === "file")
              .map((i) => i.getAsFile())
              .filter((f): f is File => Boolean(f));
            if (imgs.length) handleFiles(imgs);
          }}
          onKeyDown={(e) => {
            if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
              e.preventDefault();
              if (questionDetected) {
                if (e.shiftKey) {
                  submit();
                } else {
                  triggerAsk();
                }
              } else if (e.shiftKey) {
                triggerAsk();
              } else {
                submit();
              }
              return;
            }
            if (e.altKey && e.code === "Space") {
              e.preventDefault();
              dictationRef.current?.toggle();
              return;
            }
            if (e.key === "Escape" && dictationRef.current?.isRecording()) {
              e.preventDefault();
              dictationRef.current.cancel();
            }
          }}
          rows={3}
          placeholder={dictationUi.placeholder}
          aria-busy={dictationUi.isTranscribing || undefined}
          data-dictation-phase={dictationPhase}
          className={`w-full resize-none bg-transparent text-sm text-zinc-100 focus:outline-none leading-relaxed ${
            dictationUi.isActive ? "placeholder-rose-300/55" : "placeholder-zinc-500"
          }`}
        />

        {dictationUi.isActive && (
          <div
            className="mt-1.5 flex items-center justify-between gap-2 rounded-md border border-rose-500/20 bg-rose-500/[0.06] px-2.5 py-1 text-[11px] select-none"
            aria-label={dictationUi.ariaLabel}
            data-dictation-banner={dictationPhase}
          >
            <span className="inline-flex items-center gap-1.5 font-medium text-rose-200/95">
              {dictationUi.isTranscribing ? (
                <Loader2 className="w-3 h-3 animate-spin text-rose-300 shrink-0" />
              ) : (
                <span className="w-1.5 h-1.5 rounded-full bg-rose-400 animate-pulse shrink-0" />
              )}
              <span>{dictationUi.badgeLabel}</span>
            </span>
            <span className="text-[10px] text-rose-200/60 hidden sm:inline">
              {dictationUi.hintLabel}
            </span>
          </div>
        )}

        {attachments.length > 0 && (
          <div className="flex flex-wrap gap-2 mt-2">
            {attachments.map((att) => (
              <div
                key={att.id}
                className="flex items-center gap-1.5 rounded-md border border-zinc-800 bg-zinc-900 px-2 py-1 text-xs text-zinc-300"
              >
                <Paperclip className="w-3 h-3 text-zinc-500" />
                <span className="max-w-[160px] truncate">{att.filename}</span>
                <button
                  type="button"
                  onClick={() => setAttachments((p) => p.filter((a) => a.id !== att.id))}
                  className="text-zinc-500 hover:text-zinc-200"
                >
                  <X className="w-3 h-3" />
                </button>
              </div>
            ))}
          </div>
        )}
        {questionDetected && (
          <div className="flex items-center gap-1.5 mt-1.5 text-[11px] text-zinc-500">
            <MessageSquare className="w-3 h-3 text-zinc-500 shrink-0" />
            <span>Question detected — will answer without starting a sprint</span>
          </div>
        )}
        {error && <p className="text-xs text-rose-400 mt-1.5">{error}</p>}
      </div>

      <div
        className={`flex flex-wrap items-center justify-between gap-2 border-t px-3 py-2 bg-[#0d0d10] rounded-b-xl transition-colors ${
          dictationUi.isActive ? "border-rose-500/20" : "border-zinc-800/70"
        }`}
      >
        <div className="flex flex-wrap items-center gap-1.5">
          {!selectedProjectId && projects.length > 0 && (
            <select
              value={effectiveProjectId}
              onChange={(e) => setProjectId(e.target.value)}
              className="rounded-md border border-zinc-800 bg-zinc-900 px-2 py-1 text-xs text-zinc-200 focus:outline-none focus:border-zinc-700"
            >
              {projects.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          )}

          <input
            ref={fileRef}
            type="file"
            multiple
            accept="image/*,.txt,.md,.json,.log"
            className="hidden"
            onChange={(e) => {
              if (e.target.files?.length) handleFiles(e.target.files);
              e.target.value = "";
            }}
          />
          <button
            type="button"
            onClick={() => fileRef.current?.click()}
            className="inline-flex items-center justify-center rounded-md border border-zinc-800 bg-zinc-900 h-[28px] w-[28px] text-zinc-400 hover:text-zinc-200 hover:border-zinc-700 transition"
            title="Attach image or file"
          >
            <ImagePlus className="w-3.5 h-3.5" />
          </button>

          <DictationButton
            ref={dictationRef}
            onBeforeStart={startDictationSession}
            onLiveTranscript={handleLiveTranscript}
            onCommitSegment={handleCommitSegment}
            onSessionEnd={handleSessionEnd}
            onCancel={handleCancelDictation}
            onPhaseChange={setDictationPhase}
            onError={showTransientError}
            disabled={submitting}
          />

          {!showModelPicker ? (
            <button
              type="button"
              onClick={() => setShowModelPicker(true)}
              className={`inline-flex items-center gap-1.5 rounded-md border px-2 py-1 text-[11px] transition ${
                hasCustomOverride
                  ? "border-zinc-700 bg-zinc-900 text-zinc-200 hover:border-zinc-600"
                  : "border-zinc-800/80 bg-zinc-950/60 text-zinc-500 hover:text-zinc-300 hover:border-zinc-700"
              }`}
              title="Switch AI provider or model"
            >
              <SlidersHorizontal className="w-3 h-3" />
              <span className="truncate max-w-[180px]">
                {backend}
                {activeModelLabel ? ` · ${activeModelLabel}` : ""}
              </span>
            </button>
          ) : (
            <div className="inline-flex flex-wrap items-center gap-1.5">
              <select
                value={backend}
                onChange={(e) => {
                  setOverrideBackend(e.target.value);
                  setOverrideModel("");
                }}
                className="rounded-md border border-zinc-800 bg-zinc-900 px-2 py-1 text-xs text-zinc-300 focus:outline-none focus:border-zinc-700"
              >
                {backends.map((b) => (
                  <option key={b.id} value={b.id}>
                    {b.id}{b.installed ? (b.authenticated ? "" : " (sign in)") : " (missing)"}
                  </option>
                ))}
              </select>

              <select
                value={model}
                onChange={(e) => setOverrideModel(e.target.value)}
                className="rounded-md border border-zinc-800 bg-zinc-900 px-2 py-1 text-xs text-zinc-300 max-w-[180px] focus:outline-none focus:border-zinc-700"
              >
                <option value="">Default model</option>
                {models.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.label}
                  </option>
                ))}
              </select>

              <button
                type="button"
                onClick={() => setShowModelPicker(false)}
                className="rounded-md p-1 text-zinc-500 hover:text-zinc-200 hover:bg-zinc-900 transition"
                title="Hide model options"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            </div>
          )}
        </div>

        <div className="flex items-center gap-1.5">
          {questionDetected ? (
            <>
              <button
                type="button"
                onClick={submit}
                disabled={!prompt.trim() || !effectiveProjectId || submitting}
                title="Launch a full sprint instead (⌘⇧Enter)"
                className="inline-flex items-center gap-1.5 rounded-md border border-zinc-800 bg-zinc-900/90 px-2.5 py-1.5 text-xs font-medium text-zinc-300 hover:text-zinc-100 hover:bg-zinc-800 hover:border-zinc-700 disabled:opacity-35 disabled:cursor-not-allowed transition"
              >
                {submitting ? (
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                ) : (
                  <ArrowUp className="w-3.5 h-3.5 text-zinc-400" />
                )}
                Run sprint
              </button>

              <button
                type="button"
                onClick={triggerAsk}
                disabled={!effectiveProjectId || submitting}
                title={
                  activeProject
                    ? `Answer directly about ${activeProject.name} (⌘Enter)`
                    : "Answer directly in Quick Ask (⌘Enter)"
                }
                className="inline-flex items-center gap-1.5 rounded-md bg-zinc-100 px-3 py-1.5 text-xs font-medium text-zinc-950 hover:bg-white disabled:opacity-35 disabled:cursor-not-allowed transition"
              >
                <MessageSquare className="w-3.5 h-3.5" />
                Ask
              </button>
            </>
          ) : (
            <>
              <button
                type="button"
                onClick={triggerAsk}
                disabled={!effectiveProjectId || submitting}
                title={
                  activeProject
                    ? `Quick read-only question about ${activeProject.name} (⌘⇧Enter)`
                    : "Quick read-only question (⌘⇧Enter)"
                }
                className="inline-flex items-center gap-1.5 rounded-md border border-zinc-800 bg-zinc-900/90 px-2.5 py-1.5 text-xs font-medium text-zinc-300 hover:text-zinc-100 hover:bg-zinc-800 hover:border-zinc-700 disabled:opacity-35 disabled:cursor-not-allowed transition"
              >
                <MessageSquare className="w-3.5 h-3.5 text-zinc-400" />
                Ask
              </button>

              <button
                type="button"
                onClick={submit}
                disabled={!prompt.trim() || !effectiveProjectId || submitting}
                className="inline-flex items-center gap-1.5 rounded-md bg-zinc-100 px-3 py-1.5 text-xs font-medium text-zinc-950 hover:bg-white disabled:opacity-35 disabled:cursor-not-allowed transition"
              >
                {submitting ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <ArrowUp className="w-3.5 h-3.5" />}
                Run
              </button>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
