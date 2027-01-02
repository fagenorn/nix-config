export interface HostHealth {
  hostname: string;
  os: string;
  arch: string;
  cpus: number;
  load: [number, number, number];
  disk_free_gb: number;
  disk_total_gb: number;
  disk_used_pct: number;
}

export interface ModelOption {
  id: string;
  label: string;
}

export interface BackendStatus {
  id: string;
  label: string;
  installed: boolean;
  authenticated: boolean;
  version: string;
  auth_detail: string;
  binary: string;
  login_pending_url?: string;
  models: ModelOption[];
}

export interface Settings {
  default_backend: string;
  default_model: string;
  default_effort: string;
  max_parallel_tasks: number;
  auto_clarify: boolean;
  auto_decompose: boolean;
  event_retention_rows: number;
}

export interface Project {
  id: string;
  name: string;
  path: string;
  repo_slug: string;
  default_branch: string;
  stack: string;
  verify_cmd: string;
  deploy_cmd: string;
  ship_mode: "manual" | "auto_merge" | "auto_pr" | "pr";
  release_branch?: string;
  release_mode?: "auto" | "manual" | "none";
  release_status?: string;
  release_pr_url?: string;
  release_pending_count?: number;
  release_last_commit?: string;
  release_last_at?: string;
  release_error?: string;
  release_detail?: string;
  release_started_at?: string;
  default_backend: string;
  default_model: string;
  default_effort: string;
  instructions: string;
  archived: number;
  created_at: string;
  updated_at: string;
  active_count?: number;
  needs_you_count?: number;
  ready_count?: number;
  total_tasks?: number;
}

export type TaskStatus =
  | "queued"
  | "triaging"
  | "needs_input"
  | "planning"
  | "awaiting_approval"
  | "swarming"
  | "running"
  | "verifying"
  | "watching_ci"
  | "ready"
  | "shipping"
  | "shipped"
  | "failed"
  | "stopped"
  | "cancelled";

export interface StructuredPlanStep {
  title: string;
  detail: string;
}

export interface StructuredPlan {
  summary: string;
  steps: StructuredPlanStep[];
  impact: string;
  risks: string[];
}

export interface Task {
  id: string;
  project_id: string;
  parent_task_id: string;
  depends_on_json?: string;
  project_name?: string;
  project_repo_slug?: string;
  title: string;
  prompt: string;
  mode: "ship" | "plan" | "swarm";
  status: TaskStatus;
  backend: string;
  model: string;
  effort: string;
  session_id: string;
  branch: string;
  worktree_path: string;
  base_commit: string;
  head_commit: string;
  plan_text: string;
  plan_json?: string;
  summary_json?: string;
  diff_summary: string;
  pr_url: string;
  error: string;
  created_by: string;
  created_at: string;
  updated_at: string;
  started_at: string;
  finished_at: string;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  thinking_tokens: number;
  cost_usd: number;
  archived?: number;
  duration_seconds?: number | null;
  estimated_cost_usd?: number | null;
  open_questions?: number;
}

export interface Message {
  id: string;
  task_id: string;
  role: "user" | "assistant" | "question" | "system";
  author: string;
  content: string;
  metadata: Record<string, unknown>;
  created_at: string;
}

export interface Question {
  id: string;
  task_id: string;
  task_title?: string;
  task_status?: TaskStatus;
  task_archived?: number;
  project_id?: string;
  project_name?: string;
  prompt: string;
  options: string[];
  recommended: string;
  why?: string;
  answer: string;
  answered_by: string;
  answered_at: string;
  created_at: string;
}

export interface Attachment {
  id: string;
  task_id: string;
  filename: string;
  mime: string;
  size_bytes: number;
  created_at: string;
}

export interface TranscribeStatus {
  available: boolean;
  provider: string;
  model: string;
  state?: "ready" | "standby" | "loading" | "downloading" | "missing" | "unavailable";
  loaded?: boolean;
  resolved_model?: string;
  message?: string;
}

export interface TranscribeResult {
  ok: boolean;
  text: string;
  model: string;
  duration_ms: number;
  error?: string;
}

export interface ToolEvent {
  type: "tool";
  state: string;
  name: string;
  parameters: Record<string, unknown>;
  output: string;
  error?: { message?: string } | null;
  duration_seconds?: number | null;
}

export interface SwarmEvent {
  seq: number;
  kind: string;
  task_id: string;
  project_id: string;
  payload: Record<string, unknown>;
  created_at: string;
}

export type AskPhase = "searching" | "reading" | "querying" | "answering";

export interface AskLiveStatus {
  phase: AskPhase;
  started_at: string;
}

export interface AskTool {
  name: string;
  state?: string;
  phase?: AskPhase;
  parameters?: Record<string, unknown>;
  output?: string;
  duration_seconds?: number | null;
  started_at?: string;
}

export interface AskMessage {
  id: string;
  thread_id: string;
  role: "user" | "assistant";
  content: string;
  tools?: AskTool[];
  duration_seconds?: number | null;
  input_tokens?: number;
  output_tokens?: number;
  cache_read_tokens?: number;
  thinking_tokens?: number;
  cost_usd?: number;
  created_at: string;
}

export interface AskThread {
  id: string;
  project_id: string;
  project_name?: string;
  project_path?: string;
  project_stack?: string;
  title: string;
  status: "running" | "done" | "error" | "stopped";
  backend: string;
  model: string;
  session_id: string;
  error: string;
  input_tokens?: number;
  output_tokens?: number;
  cache_read_tokens?: number;
  thinking_tokens?: number;
  cost_usd?: number;
  created_by: string;
  created_at: string;
  updated_at: string;
  message_count?: number;
  last_answer?: string | null;
  messages?: AskMessage[];
}

export interface DiffInfo {
  head: string;
  base: string;
  files: { path: string; additions: number; deletions: number }[];
  stat: string;
  diff: string;
  truncated?: boolean;
  commits: { sha: string; subject: string; author: string; when: string }[];
  additions: number;
  deletions: number;
}

export interface ScannedRepo {
  name: string;
  path: string;
  repo_slug: string;
  default_branch: string;
  stack: string;
  verify_cmd: string;
  deploy_cmd: string;
  release_branch?: string;
  already_added: boolean;
}

export interface StackTemplate {
  label: string;
  stack: string;
  verify_cmd: string;
}

export interface BootstrapData {
  actor: string;
  host: HostHealth;
  ui_version?: string;
  settings: Settings;
  settings_version?: number;
  settings_epoch?: string;
  projects: Project[];
  tasks: Task[];
  open_questions: Question[];
  backends: BackendStatus[];
  templates: Record<string, StackTemplate>;
}

export interface TaskDetailData {
  task: Task;
  messages: Message[];
  questions: Question[];
  attachments: Attachment[];
  events: SwarmEvent[];
}

export interface QuotaBucket {
  id: string;
  label: string;
  window: string;
  remaining_pct: number | null;
  used_pct: number | null;
  reset_time: string;
  description?: string;
}

export interface AgyQuotaGroup {
  name: string;
  description?: string;
  buckets: QuotaBucket[];
}

export interface AgyQuota {
  provider: "agy";
  label: string;
  installed: boolean;
  authenticated: boolean;
  account: string;
  groups: AgyQuotaGroup[];
  note?: string;
  error: string;
}

export interface ClaudeQuotaAccount {
  name: string;
  email: string;
  plan: string;
  signed_in: boolean;
  buckets: QuotaBucket[];
  error: string;
}

export interface ClaudeQuota {
  provider: "claude";
  label: string;
  installed: boolean;
  authenticated: boolean;
  accounts: ClaudeQuotaAccount[];
  error: string;
}

export interface CodexQuota {
  provider: "codex";
  label: string;
  installed: boolean;
  authenticated: boolean;
  account: string;
  buckets: QuotaBucket[];
  credits_balance: string | null;
  last_seen_at: string;
  error: string;
}

export interface ProviderQuotas {
  fetched_at: string;
  agy: AgyQuota;
  claude: ClaudeQuota;
  codex: CodexQuota;
}

export interface SprintAnalyticsRow {
  id: string;
  title: string;
  project_id: string;
  project_name: string;
  status: TaskStatus;
  created_by?: string;
  backend: string;
  model: string;
  duration_seconds: number;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  thinking_tokens: number;
  total_tokens: number;
  cache_hit_pct: number;
  estimated_cost_usd: number;
  created_at: string;
  started_at: string;
  finished_at: string;
}

export interface ProjectAnalyticsRow {
  project_id: string;
  project_name: string;
  runs: number;
  completed: number;
  total_duration_seconds: number;
  avg_duration_seconds: number;
  total_tokens: number;
  estimated_cost_usd: number;
}

export interface ModelAnalyticsRow {
  key: string;
  backend: string;
  model: string;
  runs: number;
  total_tokens: number;
  estimated_cost_usd: number;
}

export interface QuickAskAnalytics {
  threads: number;
  total_tokens: number;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  thinking_tokens: number;
  estimated_cost_usd: number;
}

export interface InsightsData {
  quotas: ProviderQuotas;
  analytics: {
    summary: {
      total_runs: number;
      swarm_missions?: number;
      completed_runs: number;
      active_runs: number;
      failed_runs: number;
      total_tokens: number;
      input_tokens: number;
      output_tokens: number;
      cache_read_tokens: number;
      thinking_tokens: number;
      cache_hit_pct: number;
      estimated_cost_usd: number;
      avg_cost_usd: number;
      avg_duration_seconds: number;
      median_duration_seconds: number;
      total_duration_seconds: number;
      quick_ask_threads?: number;
      quick_ask_tokens?: number;
      quick_ask_cost_usd?: number;
    };
    quick_ask?: QuickAskAnalytics;
    by_project: ProjectAnalyticsRow[];
    by_model: ModelAnalyticsRow[];
    sprints: SprintAnalyticsRow[];
  };
}
