import type {
  AskThread,
  Attachment,
  BackendStatus,
  BootstrapData,
  DiffInfo,
  InsightsData,
  Project,
  ProviderQuotas,
  ScannedRepo,
  Settings,
  StackTemplate,
  Task,
  TaskDetailData,
  TranscribeResult,
  TranscribeStatus,
} from "./types";

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers || {}),
    },
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new ApiError(data.error || `HTTP ${res.status}`, res.status);
  }
  return data as T;
}

export const api = {
  bootstrap: () => req<BootstrapData>("/api/bootstrap"),
  backends: () => req<{ backends: BackendStatus[] }>("/api/backends"),
  quotas: (refresh = false) => req<ProviderQuotas>(`/api/quotas${refresh ? "?refresh=1" : ""}`),
  insights: (opts: { days?: number | null; projectId?: string | null; refresh?: boolean } = {}) => {
    const p = new URLSearchParams();
    if (opts.days) p.set("days", String(opts.days));
    if (opts.projectId) p.set("project_id", opts.projectId);
    if (opts.refresh) p.set("refresh", "1");
    const q = p.toString();
    return req<InsightsData>(`/api/insights${q ? `?${q}` : ""}`);
  },
  scanRepos: () => req<{ repos: ScannedRepo[]; templates: Record<string, StackTemplate> }>("/api/projects/scan"),
  updateSettings: (patch: Partial<Settings>) =>
    req<{ ok: boolean; settings: Settings }>("/api/settings", { method: "POST", body: JSON.stringify(patch) }),

  // agy Auth
  agyStartLogin: () => req<{ ok: boolean; url: string; output: string; error?: string }>("/api/backends/agy/login/start", { method: "POST", body: "{}" }),
  agySubmitCode: (code: string) =>
    req<{ ok: boolean; output: string; error?: string }>("/api/backends/agy/login/code", { method: "POST", body: JSON.stringify({ code }) }),
  agySetApiKey: (api_key: string) =>
    req<{ ok: boolean }>("/api/backends/agy/api-key", { method: "POST", body: JSON.stringify({ api_key }) }),

  // Projects
  onboardProject: (payload: Record<string, unknown>) =>
    req<{ ok: boolean; project: Project }>("/api/projects/onboard", { method: "POST", body: JSON.stringify(payload) }),
  cloneProject: (payload: Record<string, unknown>) =>
    req<{ ok: boolean; project: Project }>("/api/projects/clone", { method: "POST", body: JSON.stringify(payload) }),
  bootstrapProject: (payload: Record<string, unknown>) =>
    req<{ ok: boolean; project: Project; task: Task | null }>("/api/projects/bootstrap", { method: "POST", body: JSON.stringify(payload) }),
  updateProject: (id: string, patch: Partial<Project>) =>
    req<{ ok: boolean; project: Project }>(`/api/projects/${id}`, { method: "PATCH", body: JSON.stringify(patch) }),
  deleteProject: (id: string) =>
    req<{ ok: boolean }>(`/api/projects/${id}`, { method: "DELETE" }),
  releaseProject: (id: string) =>
    req<{
      ok: boolean;
      released?: boolean;
      releasing?: boolean;
      mechanism?: string;
      watching_ci?: boolean;
      pr_url?: string;
      pending_count?: number;
      already_up_to_date?: boolean;
      error?: string;
    }>(
      `/api/projects/${id}/release`,
      { method: "POST", body: "{}" }
    ),

  // Tasks
  createTask: (payload: Record<string, unknown>) =>
    req<{ ok: boolean; task: Task }>("/api/tasks", { method: "POST", body: JSON.stringify(payload) }),
  getTask: (id: string) => req<TaskDetailData>(`/api/tasks/${id}`),
  getDiff: (id: string) => req<DiffInfo>(`/api/tasks/${id}/diff`),
  answerQuestions: (taskId: string, answers: Record<string, string>) =>
    req<{ ok: boolean; open_questions: number }>(`/api/tasks/${taskId}/answer`, { method: "POST", body: JSON.stringify({ answers }) }),
  approvePlan: (taskId: string) =>
    req<{ ok: boolean }>(`/api/tasks/${taskId}/approve`, { method: "POST", body: "{}" }),
  sendMessage: (taskId: string, content: string) =>
    req<{ ok: boolean }>(`/api/tasks/${taskId}/message`, { method: "POST", body: JSON.stringify({ content }) }),
  stopTask: (taskId: string) =>
    req<{ ok: boolean; stopped: boolean }>(`/api/tasks/${taskId}/stop`, { method: "POST", body: "{}" }),
  retryTask: (taskId: string, skip_clarify = true) =>
    req<{ ok: boolean }>(`/api/tasks/${taskId}/retry`, { method: "POST", body: JSON.stringify({ skip_clarify }) }),
  shipTask: (taskId: string, opts: { push?: boolean; run_deploy?: boolean } = {}) =>
    req<{ ok: boolean; head?: string; error?: string }>(`/api/tasks/${taskId}/ship`, { method: "POST", body: JSON.stringify(opts) }),
  createPr: (taskId: string) =>
    req<{ ok: boolean; pr_url?: string; error?: string }>(`/api/tasks/${taskId}/pr`, { method: "POST", body: "{}" }),
  summarizeTask: (taskId: string, force = true) =>
    req<{ ok: boolean; summary?: Record<string, unknown>; error?: string }>(`/api/tasks/${taskId}/summarize`, {
      method: "POST",
      body: JSON.stringify({ force }),
    }),
  archiveTask: (taskId: string, archived?: boolean) =>
    req<{ ok: boolean; archived: boolean; task: Task }>(`/api/tasks/${taskId}/archive`, {
      method: "POST",
      body: JSON.stringify(archived === undefined ? {} : { archived }),
    }),
  archiveCompleted: (opts: { project_id?: string; older_than_hours?: number; keep_recent?: number } = {}) =>
    req<{ ok: boolean; archived_count: number; task_ids: string[] }>("/api/tasks/archive-completed", {
      method: "POST",
      body: JSON.stringify(opts),
    }),
  deleteTask: (taskId: string) =>
    req<{ ok: boolean }>(`/api/tasks/${taskId}`, { method: "DELETE" }),

  // Attachments
  uploadAttachment: (filename: string, mime: string, data_base64: string, task_id = "") =>
    req<{ ok: boolean; attachment: Attachment }>("/api/attachments", {
      method: "POST",
      body: JSON.stringify({ filename, mime, data_base64, task_id }),
    }),
  // Quick Ask (read-only Q&A)
  listAsks: (projectId?: string | null, limit = 50) => {
    const p = new URLSearchParams();
    if (projectId) p.set("project_id", projectId);
    if (limit) p.set("limit", String(limit));
    const q = p.toString();
    return req<{ asks: AskThread[] }>(`/api/ask${q ? `?${q}` : ""}`);
  },
  getAsk: (id: string) => req<{ ask: AskThread }>(`/api/ask/${id}`),
  ask: (payload: {
    project_id?: string;
    thread_id?: string;
    question: string;
    backend?: string;
    model?: string;
  }) => req<{ ok: boolean; ask: AskThread }>("/api/ask", { method: "POST", body: JSON.stringify(payload) }),
  stopAsk: (id: string) =>
    req<{ ok: boolean; stopped: boolean }>(`/api/ask/${id}/stop`, { method: "POST", body: "{}" }),
  turnAskIntoSprint: (
    id: string,
    opts: {
      instructions?: string;
      backend?: string;
      model?: string;
      skip_clarify?: boolean;
    } = {}
  ) =>
    req<{ ok: boolean; task: Task }>(`/api/ask/${id}/to-sprint`, {
      method: "POST",
      body: JSON.stringify(opts),
    }),
  deleteAsk: (id: string) => req<{ ok: boolean }>(`/api/ask/${id}`, { method: "DELETE" }),

  // Local Voice-to-Text (oMLX Parakeet v3)
  transcribeStatus: () => req<TranscribeStatus>("/api/transcribe/status"),
  transcribeAudio: async (
    audio: Blob,
    opts: { filename?: string; model?: string; language?: string; signal?: AbortSignal } = {}
  ): Promise<TranscribeResult> => {
    const params = new URLSearchParams();
    if (opts.filename) params.set("filename", opts.filename);
    if (opts.model) params.set("model", opts.model);
    if (opts.language) params.set("language", opts.language);
    const qs = params.toString();
    const res = await fetch(`/api/transcribe${qs ? `?${qs}` : ""}`, {
      method: "POST",
      headers: {
        "Content-Type": audio.type || "audio/wav",
        ...(opts.filename ? { "X-Audio-Filename": opts.filename } : {}),
      },
      body: audio,
      signal: opts.signal,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.error || `Transcription failed (HTTP ${res.status})`);
    }
    return data as TranscribeResult;
  },
};
