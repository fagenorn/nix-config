import { useEffect, useRef, useState } from "react";
import { ArrowUp, ImagePlus, KeyRound, Loader2, MessageSquare, Paperclip, SlidersHorizontal, X } from "lucide-react";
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

const QUESTION_PREFIX_RE =
  /^(?:how\s+many|show\s+me|tell\s+me|how|what|who|where|when|why|is|are|does|did|explain|list)(?:'s)?(?:\s|$)/i;

const ACTION_MUTATION_RE =
  /\b(?:fix|add|build|implement|change|update|create|remove|delete|refactor|redesign|deploy|ship|migrate|make\s+it)\b/i;

export function looksLikeQuestion(text: string): boolean {
  const trimmed = (text || "").trim();
  if (!trimmed) return false;
  if (ACTION_MUTATION_RE.test(trimmed)) return false;
  return trimmed.endsWith("?") || QUESTION_PREFIX_RE.test(trimmed);
}

const ENV_KEY_RE = /^[A-Za-z_][A-Za-z0-9_]*$/;

export function parseEphemeralEnvText(raw: string): {
  env: Record<string, string>;
  count: number;
  error: string;
} {
  const env: Record<string, string> = {};
  const lines = (raw || "").split(/\r?\n/);
  for (let i = 0; i < lines.length; i += 1) {
    const trimmed = lines[i].trim();
    if (!trimmed || trimmed.startsWith("#")) continue;
    const withoutExport = trimmed.startsWith("export ") ? trimmed.slice(7).trim() : trimmed;
    const eqIdx = withoutExport.indexOf("=");
    if (eqIdx <= 0) {
      return { env: {}, count: 0, error: `Env line ${i + 1} must be KEY=VALUE` };
    }
    const key = withoutExport.slice(0, eqIdx).trim();
    let val = withoutExport.slice(eqIdx + 1);
    if (!ENV_KEY_RE.test(key)) {
      return { env: {}, count: 0, error: `Invalid env variable name "${key}" on line ${i + 1}` };
    }
    if (
      val.length >= 2 &&
      ((val.startsWith('"') && val.endsWith('"')) || (val.startsWith("'") && val.endsWith("'")))
    ) {
      val = val.slice(1, -1);
    }
    env[key] = val;
  }
  return { env, count: Object.keys(env).length, error: "" };
}

interface Props {
  projects: Project[];
  selectedProjectId: string | null;
  backends: BackendStatus[];
  settings: Settings;
  onCreated: (taskId: string, mode: Task["mode"]) => void;
  onQuickAsk: (opts: { projectId: string; question: string; backend: string; model: string }) => Promise<void> | void;
}

export function TaskComposer({
  projects,
  selectedProjectId,
  backends,
  settings,
  onCreated,
  onQuickAsk,
}: Props) {
  const [projectId, setProjectId] = useState<string>(selectedProjectId || projects[0]?.id || "");
  const validSelected =
    selectedProjectId && projects.some((p) => p.id === selectedProjectId) ? selectedProjectId : "";
  const validLocal = projectId && projects.some((p) => p.id === projectId) ? projectId : "";
  const effectiveProjectId = validSelected || validLocal || projects[0]?.id || "";
  const activeProject = projects.find((p) => p.id === effectiveProjectId);

  const [prompt, setPrompt] = useState("");
  const [overrideBackend, setOverrideBackend] = useState<string | null>(null);
  const [overrideModel, setOverrideModel] = useState<string | null>(null);
  const [showModelPicker, setShowModelPicker] = useState(false);
  const [showEnvPanel, setShowEnvPanel] = useState(false);
  const [envText, setEnvText] = useState("");
  const [attachments, setAttachments] = useState<Attachment[]>([]);
  const [uploadingCount, setUploadingCount] = useState(0);
  const [submitting, setSubmitting] = useState(false);
  const submittingRef = useRef(false);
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
  const parsedEnv = parseEphemeralEnvText(envText);
  const questionDetected = attachments.length === 0 && parsedEnv.count === 0 && looksLikeQuestion(prompt);
  const primaryAction = questionDetected ? "ask" : "sprint";

  async function handleFiles(files: FileList | File[]) {
    for (const file of Array.from(files)) {
      if (file.size > 15 * 1024 * 1024) {
        setError(`File ${file.name} is over 15 MB`);
        continue;
      }
      setUploadingCount((c) => c + 1);
      const reader = new FileReader();
      reader.onload = async () => {
        try {
          const res = await api.uploadAttachment(file.name, file.type || "image/png", String(reader.result));
          setAttachments((prev) => [...prev, res.attachment]);
        } catch (e: unknown) {
          setError(e instanceof Error ? e.message : "Upload failed");
        } finally {
          setUploadingCount((c) => Math.max(0, c - 1));
        }
      };
      reader.onerror = () => {
        setError(`Failed to read ${file.name}`);
        setUploadingCount((c) => Math.max(0, c - 1));
      };
      reader.onabort = () => {
        setUploadingCount((c) => Math.max(0, c - 1));
      };
      reader.readAsDataURL(file);
    }
  }

  async function submit() {
    if (
      !prompt.trim() ||
      !effectiveProjectId ||
      submittingRef.current ||
      submitting ||
      uploadingCount > 0 ||
      dictationPhase !== "idle"
    ) {
      return;
    }
    const envParsed = parseEphemeralEnvText(envText);
    if (envParsed.error) {
      showTransientError(envParsed.error);
      return;
    }
    submittingRef.current = true;
    setSubmitting(true);
    setError("");
    try {
      const payload: Record<string, unknown> = {
        project_id: effectiveProjectId,
        prompt: prompt.trim(),
        mode: "ship",
        backend,
        model,
        attachment_ids: attachments.map((a) => a.id),
      };
      if (envParsed.count > 0) {
        payload.ephemeral_env = envParsed.env;
      }
      const res = await api.createTask(payload);
      promptRef.current = "";
      setPrompt("");
      setAttachments([]);
      setEnvText("");
      setShowEnvPanel(false);
      onCreated(res.task.id, "ship");
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Failed to start task");
    } finally {
      submittingRef.current = false;
      setSubmitting(false);
    }
  }

  async function triggerAsk() {
    if (!effectiveProjectId || submittingRef.current || submitting || uploadingCount > 0 || dictationPhase !== "idle") {
      return;
    }
    const q = prompt.trim();
    submittingRef.current = true;
    setSubmitting(true);
    setError("");
    try {
      await onQuickAsk({ projectId: effectiveProjectId, question: q, backend, model });
      if (q) {
        promptRef.current = "";
        setPrompt("");
      }
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Failed to send question");
    } finally {
      submittingRef.current = false;
      setSubmitting(false);
    }
  }

  const idlePlaceholder = activeProject
    ? `Ask a question or describe what to build in ${activeProject.name}…`
    : "Select or add a project to begin…";
  const dictationUi = getDictationInputPresentation(dictationPhase, idlePlaceholder);

  return (
    <div
      data-dictation-phase={dictationPhase}
      data-dictation-locked={dictationUi.isLocked ? "true" : undefined}
      data-composer-primary-action={primaryAction}
      className={`relative rounded-xl border transition-all duration-200 ${
        dictationPhase === "recording"
          ? "border-rose-500/45 bg-zinc-900/60 ring-1 ring-rose-500/20 shadow-[0_0_24px_-12px_rgba(244,63,94,0.45)]"
          : dictationPhase === "transcribing"
          ? "border-rose-400/35 bg-zinc-900/60 ring-1 ring-rose-400/15"
          : "border-zinc-800/90 bg-[#111114] focus-within:border-zinc-700"
      }`}
      onDragOver={(e) => e.preventDefault()}
      onDrop={(e) => {
        e.preventDefault();
        if (dictationUi.isLocked) return;
        if (e.dataTransfer.files?.length) handleFiles(e.dataTransfer.files);
      }}
    >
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
              const runAsk = e.shiftKey ? primaryAction !== "ask" : primaryAction === "ask";
              if (runAsk) {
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

        {(attachments.length > 0 || uploadingCount > 0) && (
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
            {uploadingCount > 0 && (
              <div className="flex items-center gap-1.5 rounded-md border border-zinc-800 bg-zinc-900/70 px-2 py-1 text-xs text-zinc-400">
                <Loader2 className="w-3 h-3 animate-spin" />
                <span>Uploading {uploadingCount > 1 ? `${uploadingCount} files…` : "attachment…"}</span>
              </div>
            )}
          </div>
        )}
        {questionDetected && (
          <div className="flex items-center gap-1.5 mt-1.5 text-[11px] text-zinc-500">
            <MessageSquare className="w-3 h-3 text-zinc-500 shrink-0" />
            <span>Question detected — will answer without starting a sprint</span>
          </div>
        )}
        {error && <p className="text-xs text-rose-400 mt-1.5">{error}</p>}

        {showEnvPanel && (
          <div className="mt-2.5 rounded-lg border border-zinc-800/90 bg-zinc-950/80 p-2.5 space-y-1.5">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-1.5 text-[11px] font-medium text-zinc-300">
                <KeyRound className="w-3 h-3 text-amber-400/90 shrink-0" />
                <span>Env / Secrets (memory-only)</span>
              </div>
              <div className="flex items-center gap-2">
                <span className="text-[10px] text-zinc-500 hidden sm:inline">
                  RAM-only for this run · never saved or logged
                </span>
                {envText && (
                  <button
                    type="button"
                    onClick={() => setEnvText("")}
                    className="text-[11px] text-zinc-500 hover:text-zinc-200 transition"
                  >
                    Clear
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => setShowEnvPanel(false)}
                  className="rounded p-0.5 text-zinc-500 hover:text-zinc-200"
                  title="Collapse env panel"
                >
                  <X className="w-3 h-3" />
                </button>
              </div>
            </div>
            <textarea
              value={envText}
              onChange={(e) => setEnvText(e.target.value)}
              rows={3}
              autoComplete="off"
              spellCheck={false}
              placeholder={"KEY=VALUE (one per line)\nAPI_TOKEN=..."}
              className="w-full resize-y rounded-md border border-zinc-800/90 bg-[#0b0b0e] px-2.5 py-1.5 font-mono text-xs text-zinc-200 placeholder-zinc-600 focus:outline-none focus:border-zinc-700"
            />
            {parsedEnv.error && <p className="text-[11px] text-rose-400">{parsedEnv.error}</p>}
          </div>
        )}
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

          <button
            type="button"
            onClick={() => setShowEnvPanel((v) => !v)}
            className={`inline-flex items-center gap-1.5 rounded-md border px-2 py-1 text-[11px] transition ${
              showEnvPanel || parsedEnv.count > 0
                ? "border-amber-500/40 bg-amber-500/10 text-amber-200 hover:border-amber-400/60"
                : "border-zinc-800/80 bg-zinc-950/60 text-zinc-500 hover:text-zinc-300 hover:border-zinc-700"
            }`}
            title="Env / Secrets (memory-only)"
          >
            <KeyRound className="w-3 h-3" />
            <span>{parsedEnv.count > 0 ? `Env (${parsedEnv.count})` : "Env"}</span>
          </button>
        </div>

        <div className="flex items-center gap-1.5">
          {primaryAction === "ask" ? (
            <>
              <button
                type="button"
                onClick={submit}
                disabled={!prompt.trim() || !effectiveProjectId || submitting || uploadingCount > 0 || dictationUi.isLocked}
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
                onClick={() => void triggerAsk()}
                disabled={!effectiveProjectId || submitting || uploadingCount > 0 || dictationUi.isLocked}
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
                onClick={() => void triggerAsk()}
                disabled={!effectiveProjectId || submitting || uploadingCount > 0 || dictationUi.isLocked}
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
                disabled={!prompt.trim() || !effectiveProjectId || submitting || uploadingCount > 0 || dictationUi.isLocked}
                data-composer-primary-button="sprint"
                title="Start a sprint (⌘Enter)"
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
