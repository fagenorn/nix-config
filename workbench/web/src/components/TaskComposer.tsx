import { useEffect, useRef, useState } from "react";
import { ArrowUp, ImagePlus, Loader2, MessageSquare, Paperclip, SlidersHorizontal, X } from "lucide-react";
import { api } from "../api";
import {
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
import {
  type ComposerDraft,
  consumeComposerDraft,
  looksLikeQuestion,
  resolveComposerRouting,
  resolveComposerShortcutAction,
  type SprintHandoffContext,
} from "./composerHandoff";

export { looksLikeQuestion, type ComposerDraft };

interface Props {
  projects: Project[];
  selectedProjectId: string | null;
  backends: BackendStatus[];
  settings: Settings;
  draft?: ComposerDraft | null;
  onDraftConsumed?: (nonce: number) => void;
  onCreated: (taskId: string, mode: Task["mode"]) => void;
  onQuickAsk: (opts: { projectId: string; question: string; backend: string; model: string }) => void;
}

export function TaskComposer({
  projects,
  selectedProjectId,
  backends,
  settings,
  draft,
  onDraftConsumed,
  onCreated,
  onQuickAsk,
}: Props) {
  const [projectId, setProjectId] = useState<string>(selectedProjectId || projects[0]?.id || "");
  const effectiveProjectId = selectedProjectId || projectId || projects[0]?.id || "";
  const activeProject = projects.find((p) => p.id === effectiveProjectId);

  const [prompt, setPrompt] = useState("");
  const [sprintHandoff, setSprintHandoff] = useState<SprintHandoffContext | null>(null);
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
  const focusTimerRef = useRef<number | null>(null);
  const lastConsumedDraftNonceRef = useRef<number | null>(null);

  useEffect(() => {
    const res = consumeComposerDraft(draft, lastConsumedDraftNonceRef.current, selectedProjectId);
    if (!res.applied || !draft) return;

    lastConsumedDraftNonceRef.current = res.nextConsumedNonce;
    if (res.nextProjectId) {
      setProjectId(res.nextProjectId);
    }
    const nextText = res.nextPrompt ?? "";
    promptRef.current = nextText;
    setPrompt(nextText);
    setError("");
    setSprintHandoff(res.nextHandoff ?? null);
    onDraftConsumed?.(draft.nonce);

    if (focusTimerRef.current !== null) {
      window.clearTimeout(focusTimerRef.current);
    }
    focusTimerRef.current = window.setTimeout(() => {
      focusTimerRef.current = null;
      const el = textareaRef.current;
      if (el) {
        el.scrollIntoView?.({ behavior: "smooth", block: "center" });
        el.focus();
        el.setSelectionRange(el.value.length, el.value.length);
      }
    }, 50);
  }, [draft, selectedProjectId, onDraftConsumed]);

  useEffect(() => {
    return () => {
      if (errorTimerRef.current !== null) window.clearTimeout(errorTimerRef.current);
      if (focusTimerRef.current !== null) window.clearTimeout(focusTimerRef.current);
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
  const routing = resolveComposerRouting({
    prompt,
    attachmentCount: attachments.length,
    sprintLocked: Boolean(sprintHandoff),
  });
  const questionDetected = routing.questionDetected;

  function clearSprintDraft() {
    promptRef.current = "";
    setPrompt("");
    setSprintHandoff(null);
    setError("");
  }

  function dismissSprintHandoff() {
    setSprintHandoff(null);
  }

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
    if (!prompt.trim() || !effectiveProjectId || submitting || dictationPhase !== "idle") return;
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
      promptRef.current = "";
      setPrompt("");
      setAttachments([]);
      setSprintHandoff(null);
      onCreated(res.task.id, "ship");
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Failed to start task");
    } finally {
      setSubmitting(false);
    }
  }

  function triggerAsk() {
    if (!effectiveProjectId || submitting || dictationPhase !== "idle") return;
    const q = prompt.trim();
    if (q) {
      promptRef.current = "";
      setPrompt("");
    }
    setSprintHandoff(null);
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
      data-dictation-locked={dictationUi.isLocked ? "true" : undefined}
      data-composer-primary-action={routing.primaryAction}
      data-sprint-handoff={sprintHandoff?.source}
      className={`relative rounded-xl border transition-all duration-200 ${
        dictationPhase === "recording"
          ? "border-rose-500/45 bg-zinc-900/60 ring-1 ring-rose-500/20 shadow-[0_0_24px_-12px_rgba(244,63,94,0.45)]"
          : dictationPhase === "transcribing"
          ? "border-rose-400/35 bg-zinc-900/60 ring-1 ring-rose-400/15"
          : sprintHandoff
          ? "border-zinc-700/90 bg-[#111114] focus-within:border-zinc-600"
          : "border-zinc-800/90 bg-[#111114] focus-within:border-zinc-700"
      }`}
      onDragOver={(e) => e.preventDefault()}
      onDrop={(e) => {
        e.preventDefault();
        if (dictationUi.isLocked) return;
        if (e.dataTransfer.files?.length) handleFiles(e.dataTransfer.files);
      }}
    >
      {sprintHandoff && (
        <div
          data-sprint-handoff-banner={sprintHandoff.source}
          className="flex items-center justify-between gap-2 border-b border-zinc-800/80 bg-zinc-900/60 px-3.5 py-2 rounded-t-xl text-xs"
        >
          <div className="flex items-center gap-2 min-w-0">
            <MessageSquare className="w-3.5 h-3.5 text-zinc-400 shrink-0" />
            <span className="font-medium text-zinc-200 shrink-0">
              Sprint draft from Quick Ask
            </span>
            <span className="text-[11px] text-zinc-500 truncate hidden sm:inline">
              Edit if needed, then start sprint
            </span>
          </div>
          <div className="flex items-center gap-1 shrink-0">
            <button
              type="button"
              onClick={clearSprintDraft}
              disabled={submitting || dictationUi.isLocked}
              className="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[11px] text-zinc-400 hover:text-zinc-100 hover:bg-zinc-800/90 disabled:opacity-40 transition"
              title="Clear draft and return to normal mode"
            >
              Clear
            </button>
            <button
              type="button"
              onClick={dismissSprintHandoff}
              disabled={submitting || dictationUi.isLocked}
              data-sprint-handoff-dismiss="true"
              aria-label="Dismiss Quick Ask handoff"
              className="inline-flex items-center justify-center rounded-md p-1 text-zinc-400 hover:text-zinc-100 hover:bg-zinc-800/90 disabled:opacity-40 transition"
              title="Dismiss handoff lock and keep draft text"
            >
              <X className="w-3 h-3" />
            </button>
          </div>
        </div>
      )}
      <div className="p-3.5 pb-2">
        <textarea
          ref={textareaRef}
          value={prompt}
          readOnly={dictationUi.isLocked}
          aria-readonly={dictationUi.isLocked || undefined}
          onChange={(e) => {
            if (dictationUi.isLocked) return;
            const nextVal = e.target.value;
            promptRef.current = nextVal;
            setPrompt(nextVal);
            if (sprintHandoff && !nextVal.trim()) {
              setSprintHandoff(null);
            }
          }}
          onPaste={(e) => {
            if (dictationUi.isLocked) {
              e.preventDefault();
              return;
            }
            const imgs = Array.from(e.clipboardData.items)
              .filter((i) => i.kind === "file")
              .map((i) => i.getAsFile())
              .filter((f): f is File => Boolean(f));
            if (imgs.length) handleFiles(imgs);
          }}
          onKeyDown={(e) => {
            if (e.altKey && e.code === "Space") {
              e.preventDefault();
              dictationRef.current?.toggle();
              return;
            }
            if (e.key === "Escape" && dictationRef.current?.isRecording()) {
              e.preventDefault();
              dictationRef.current.cancel();
              return;
            }
            if (dictationUi.isLocked) {
              return;
            }
            if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
              e.preventDefault();
              if (resolveComposerShortcutAction(routing, e.shiftKey) === "ask") {
                triggerAsk();
              } else {
                submit();
              }
            }
          }}
          rows={3}
          placeholder={dictationUi.placeholder}
          aria-busy={dictationUi.isTranscribing || undefined}
          data-dictation-phase={dictationPhase}
          data-dictation-locked={dictationUi.isLocked ? "true" : undefined}
          className={`w-full resize-none bg-transparent text-sm focus:outline-none leading-relaxed transition-colors ${
            dictationUi.isLocked
              ? "text-zinc-500 placeholder-zinc-600 cursor-not-allowed opacity-70"
              : "text-zinc-100 placeholder-zinc-500"
          }`}
        />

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
          {routing.primaryAction === "ask" ? (
            <>
              <button
                type="button"
                onClick={submit}
                disabled={!prompt.trim() || !effectiveProjectId || submitting || dictationUi.isLocked}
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
                disabled={!effectiveProjectId || submitting || dictationUi.isLocked}
                data-composer-primary-button="ask"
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
                disabled={!effectiveProjectId || submitting || dictationUi.isLocked}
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
                disabled={!prompt.trim() || !effectiveProjectId || submitting || dictationUi.isLocked}
                data-composer-primary-button="sprint"
                title={
                  routing.sprintLocked
                    ? "Start a sprint from this Quick Ask draft (⌘Enter)"
                    : "Start a sprint (⌘Enter)"
                }
                className="inline-flex items-center gap-1.5 rounded-md bg-zinc-100 px-3 py-1.5 text-xs font-medium text-zinc-950 hover:bg-white disabled:opacity-35 disabled:cursor-not-allowed transition"
              >
                {submitting ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <ArrowUp className="w-3.5 h-3.5" />}
                {routing.sprintLocked ? "Start sprint" : "Run"}
              </button>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
