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
  release_last_at?: string;
  release_error?: string;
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
  | "stopped";

export interface Task {
  id: string;
  project_id: string;
  parent_task_id: string;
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
  project_id?: string;
  project_name?: string;
  prompt: string;
  options: string[];
  recommended: string;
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

export interface ToolEvent {
  type: "tool";
  state: string;
  name: string;
  parameters: Record<string, unknown>;
  output: string;
  error?: { message?: string } | null;
  duration_seconds?: number;
}

export interface SwarmEvent {
  seq: number;
  kind: string;
  task_id: string;
  project_id: string;
  payload: Record<string, unknown>;
  created_at: string;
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
  settings: Settings;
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
