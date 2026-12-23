import { useEffect, useRef, useState } from "react";
import { ArrowUp, ImagePlus, Loader2, MessageSquare, Paperclip, SlidersHorizontal, X } from "lucide-react";
import { api } from "../api";
import { spliceTranscript } from "../audio/voiceCapture";
import type { Attachment, BackendStatus, Project, Settings, Task } from "../types";
import { DictationButton, type DictationHandle } from "./DictationButton";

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
  const fileRef = useRef<HTMLInputElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const dictationRef = useRef<DictationHandle>(null);
  const savedSelRef = useRef<{ start: number; end: number } | null>(null);
  const pendingCursorRef = useRef<number | null>(null);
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

  function snapshotSelection() {
    const el = textareaRef.current;
    if (el) {
      const pos = el.selectionStart ?? prompt.length;
      savedSelRef.current = { start: pos, end: el.selectionEnd ?? pos };
    } else {
      savedSelRef.current = { start: prompt.length, end: prompt.length };
    }
  }

  function handleTranscript(text: string) {
    const capturedSel = savedSelRef.current;
    setPrompt((prev) => {
      const sel = capturedSel ?? { start: prev.length, end: prev.length };
      const { nextValue, nextCursor } = spliceTranscript(prev, sel.start, sel.end, text);
      pendingCursorRef.current = nextCursor;
      return nextValue;
    });
    requestAnimationFrame(() => {
      const pos = pendingCursorRef.current;
      const el = textareaRef.current;
      if (el && pos !== null) {
        el.focus();
        el.setSelectionRange(pos, pos);
        savedSelRef.current = { start: pos, end: pos };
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

  return (
    <div
      className="rounded-xl border border-zinc-800/90 bg-[#111114] focus-within:border-zinc-700 transition-colors"
      onDragOver={(e) => e.preventDefault()}
      onDrop={(e) => {
        e.preventDefault();
        if (e.dataTransfer.files?.length) handleFiles(e.dataTransfer.files);
      }}
    >
      <div className="p-3.5 pb-2">
        <textarea
          ref={textareaRef}
          value={prompt}
          onChange={(e) => setPrompt(e.target.value)}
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
              if (e.shiftKey) {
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
          placeholder={
            activeProject
              ? `Ask a question or describe what to build in ${activeProject.name}…`
              : "Select or add a project to begin…"
          }
          className="w-full resize-none bg-transparent text-sm text-zinc-100 placeholder-zinc-500 focus:outline-none leading-relaxed"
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
        {error && <p className="text-xs text-rose-400 mt-1.5">{error}</p>}
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-zinc-800/70 px-3 py-2 bg-[#0d0d10] rounded-b-xl">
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
            onBeforeStart={snapshotSelection}
            onTranscript={handleTranscript}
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
        </div>
      </div>
    </div>
  );
}
