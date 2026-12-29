import type { Message, StructuredPlan, Task, TaskStatus, ToolEvent } from "../types";

export interface ExecutiveSummary {
  headline: string;
  highlights: string[];
  whyItMatters: string;
  verified: string;
  structured: boolean;
}

function stripMarkdownNoise(text: string): string {
  return text
    .replace(/\[([^\]]+)\]\((?:file|https?):\/\/[^\s)]+\)/g, "$1")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/\*\*([^*]+)\*\*/g, "$1")
    .replace(/\*([^*]+)\*/g, "$1")
    .replace(/\s+/g, " ")
    .trim();
}

/**
 * Extract a structured, layman-friendly Proposed Plan from `task.plan_json`.
 */
export function extractStructuredPlan(task: Task): StructuredPlan | null {
  if (!task.plan_json) return null;
  try {
    const parsed = JSON.parse(task.plan_json) as {
      summary?: string;
      steps?: { title?: string; detail?: string }[];
      impact?: string;
      risks?: string[];
    };
    const summary = parsed.summary ? stripMarkdownNoise(parsed.summary) : "";
    const steps = (parsed.steps || [])
      .filter((s) => s && (s.title || s.detail))
      .slice(0, 5)
      .map((s) => ({
        title: stripMarkdownNoise(s.title || ""),
        detail: stripMarkdownNoise(s.detail || ""),
      }));
    const impact = parsed.impact ? stripMarkdownNoise(parsed.impact) : "";
    const risks = (parsed.risks || [])
      .filter((r): r is string => typeof r === "string" && r.trim().length > 0)
      .slice(0, 2)
      .map((r) => stripMarkdownNoise(r));
    if (!summary && steps.length === 0) return null;
    return { summary, steps, impact, risks };
  } catch {
    return null;
  }
}

/**
 * Extract a concise, layman-friendly Executive Summary from:
 * 1. Dedicated translated `task.summary_json` (preferred — zero jargon)
 * 2. Explicit ```summary JSON block in latest assistant message
 * 3. Clean fallback distillation
 */
export function extractExecutiveSummary(messages: Message[], task: Task): ExecutiveSummary | null {
  if (task.summary_json) {
    try {
      const parsed = JSON.parse(task.summary_json) as {
        headline?: string;
        what_changed?: string[];
        highlights?: string[];
        why_it_matters?: string;
        status_note?: string;
        verified?: string;
      };
      if (parsed.headline) {
        const items = (parsed.what_changed || parsed.highlights || [])
          .filter((x): x is string => typeof x === "string" && x.trim().length > 0)
          .slice(0, 4)
          .map((x) => stripMarkdownNoise(x));
        return {
          headline: stripMarkdownNoise(parsed.headline),
          highlights: items,
          whyItMatters: parsed.why_it_matters ? stripMarkdownNoise(parsed.why_it_matters) : "",
          verified: stripMarkdownNoise(parsed.status_note || parsed.verified || ""),
          structured: true,
        };
      }
    } catch {
      // fall through
    }
  }

  const assistantMsgs = messages.filter((m) => m.role === "assistant" && m.content.trim());
  if (assistantMsgs.length === 0) return null;

  for (let i = assistantMsgs.length - 1; i >= 0; i--) {
    const content = assistantMsgs[i].content;
    const match = content.match(/```summary\s*(\{[\s\S]*?\})\s*```/);
    if (match) {
      try {
        const parsed = JSON.parse(match[1]) as {
          headline?: string;
          what_changed?: string[];
          highlights?: string[];
          why_it_matters?: string;
          status_note?: string;
          verified?: string;
        };
        if (parsed.headline) {
          return {
            headline: stripMarkdownNoise(parsed.headline),
            highlights: (parsed.what_changed || parsed.highlights || [])
              .filter((x): x is string => typeof x === "string" && x.trim().length > 0)
              .slice(0, 4)
              .map((x) => stripMarkdownNoise(x)),
            whyItMatters: parsed.why_it_matters ? stripMarkdownNoise(parsed.why_it_matters) : "",
            verified: stripMarkdownNoise(parsed.status_note || parsed.verified || ""),
            structured: true,
          };
        }
      } catch {
        // fall through
      }
    }
  }

  // Fallback for tasks whose dedicated summary hasn't been generated yet
  const verified =
    task.status === "shipped"
      ? "Verified and published."
      : task.error
      ? "Checks reported an issue — see details below."
      : task.status === "ready"
      ? "Build and verification checks completed."
      : "";

  return {
    headline: task.title,
    highlights: [],
    whyItMatters: "",
    verified,
    structured: false,
  };
}

function basename(path: string): string {
  const clean = path.replace(/\\/g, "/").replace(/\/+$/, "");
  const parts = clean.split("/").filter(Boolean);
  return parts[parts.length - 1] || path;
}

export interface HumanizableTool {
  name?: string;
  parameters?: Record<string, unknown>;
}

/**
 * Translate raw agent tool calls into calm, plain-English activity lines
 * readable by both business stakeholders and engineers.
 */
export function humanizeTool(tool: ToolEvent | HumanizableTool): string {
  const name = (tool.name || "").toLowerCase();
  const p = tool.parameters || {};
  const cmd = String(p.CommandLine || p.command || p.cmd || "").trim();
  const file = String(p.Path || p.file_path || p.path || p.TargetFile || p.target || p.DirectoryPath || "").trim();
  const query = String(p.query || p.Query || p.pattern || p.Pattern || "").trim();

  if (name === "verify" || name === "verify-after-rebase") {
    return "Running automated quality & test checks";
  }
  if (name === "deploy") {
    return "Deploying updates";
  }

  if (name.includes("read") || name.includes("view") || name === "cat") {
    return file ? `Reading ${basename(file)}` : "Reading project files";
  }
  if (name.includes("edit") || name.includes("replace") || name.includes("patch")) {
    return file ? `Updating ${basename(file)}` : "Updating code";
  }
  if (name.includes("write") || name.includes("create")) {
    return file ? `Creating ${basename(file)}` : "Creating files";
  }
  if (name.includes("grep") || name.includes("find") || name.includes("search") || name.includes("glob")) {
    if (query) return `Searching for "${query.slice(0, 36)}"`;
    return file ? `Searching ${basename(file)}` : "Searching codebase";
  }
  if (name.includes("list") || name === "ls") {
    return file ? `Inspecting ${basename(file)}` : "Exploring project layout";
  }
  if (name.includes("web") || name.includes("fetch") || name.includes("browser")) {
    return "Checking documentation & live preview";
  }

  if (cmd) {
    const low = cmd.toLowerCase();
    if (/\b(psql|sqlite3|mysql|duckdb|clickhouse-client)\b/.test(low)) {
      return "Running database query";
    }
    if (low.includes("test") || low.includes("pytest") || low.includes("vitest") || low.includes("playwright") || low.includes("unittest")) {
      return "Running automated tests";
    }
    if (low.includes("lint") || low.includes("format") || low.includes("eslint") || low.includes("mypy") || low.includes("tsc")) {
      return "Checking code style & quality";
    }
    if (low.includes("build") || low.includes("compile") || low.includes("vite") || low.includes("nix ")) {
      return "Building project";
    }
    if (low.includes("git commit") || low.includes("git add")) {
      return "Saving progress checkpoint";
    }
    if (low.includes("git log") || low.includes("git status") || low.includes("git diff") || low.includes("git show")) {
      return "Checking recent git history";
    }
    if (low.includes("git ") || low.includes("gh ")) {
      return "Checking project history & pull requests";
    }
    if (/^(rg|grep|ag|fd|find)\b/.test(low)) {
      return "Searching codebase";
    }
    if (/^(cat|head|tail|sed|awk|wc)\b/.test(low)) {
      return "Reading project files";
    }
    if (/^(ls|tree)\b/.test(low)) {
      return "Inspecting project layout";
    }
    if (/^(curl|http|wget)\b/.test(low)) {
      return "Checking live endpoint";
    }
    if (low.includes("install") || low.includes("restore") || low.includes("npm") || low.includes("pnpm")) {
      return "Preparing dependencies";
    }
    return "Running command";
  }

  return "Checking project context";
}

export function humanizeAskPhase(phase?: string): string {
  switch (phase) {
    case "searching":
      return "Searching project…";
    case "reading":
      return "Reading files…";
    case "querying":
      return "Running live query…";
    case "answering":
      return "Writing answer…";
    default:
      return "Inspecting project…";
  }
}

export function humanizePhase(status: TaskStatus): string {
  switch (status) {
    case "queued":
      return "Queued to start shortly…";
    case "triaging":
      return "Understanding your request and reviewing the project…";
    case "needs_input":
      return "Waiting on a quick answer from you";
    case "planning":
      return "Drafting and refining your plan…";
    case "awaiting_approval":
      return "Plan is ready for your approval";
    case "swarming":
      return "Working across multiple parallel tracks…";
    case "running":
      return "Building and testing your changes…";
    case "verifying":
      return "Running automated quality & test checks…";
    case "watching_ci":
      return "Running final cloud checks before publishing…";
    case "ready":
      return "Changes are ready to review and publish";
    case "shipping":
      return "Publishing changes to the project…";
    case "shipped":
      return "Changes have been published";
    case "failed":
      return "Ran into an issue — see details below";
    case "stopped":
      return "Paused";
    case "cancelled":
      return "Cancelled";
  }
}

export interface PrereqRef {
  id: string;
  title: string;
  status?: TaskStatus;
}

/**
 * Safely parse a task's `depends_on_json` JSON array into prerequisite task IDs.
 */
export function parseDependsOn(dependsOnJson?: string): string[] {
  if (!dependsOnJson) return [];
  try {
    const parsed = JSON.parse(dependsOnJson);
    if (!Array.isArray(parsed)) return [];
    const seen = new Set<string>();
    const out: string[] = [];
    for (const item of parsed) {
      if (typeof item === "string") {
        const trimmed = item.trim();
        if (trimmed && !seen.has(trimmed)) {
          seen.add(trimmed);
          out.push(trimmed);
        }
      }
    }
    return out;
  } catch {
    return [];
  }
}

/**
 * Return prerequisites in `depends_on_json` that are not yet ready or shipped.
 */
export function getUnmetPrerequisites(
  task: Pick<Task, "depends_on_json">,
  taskLookup: Map<string, Task> | Task[]
): PrereqRef[] {
  const depIds = parseDependsOn(task.depends_on_json);
  if (depIds.length === 0) return [];
  const map =
    taskLookup instanceof Map
      ? taskLookup
      : new Map(taskLookup.map((t) => [t.id, t]));
  const unmet: PrereqRef[] = [];
  for (const id of depIds) {
    const dep = map.get(id);
    if (dep && (dep.status === "ready" || dep.status === "shipped")) {
      continue;
    }
    unmet.push({
      id,
      title: dep?.title || id,
      status: dep?.status,
    });
  }
  return unmet;
}

/**
 * Format unmet prerequisites into a concise "Waiting on <prereq title(s)>" label.
 */
export function formatWaitingOn(prereqs: PrereqRef[]): string {
  if (prereqs.length === 0) return "";
  if (prereqs.length <= 2) {
    return `Waiting on ${prereqs.map((p) => p.title).join(", ")}`;
  }
  return `Waiting on ${prereqs[0].title}, ${prereqs[1].title} +${prereqs.length - 2} more`;
}

/**
 * Convert technical diff summaries like "+387 -8 (20 files) · CI passed (1 checks)"
 * into a concise plain-English change label.
 */
export function humanizeDiffSummary(raw: string): string {
  if (!raw) return "";
  if (raw.includes("workers done")) {
    return raw.replace("workers done", "tracks complete");
  }
  const fileMatch = raw.match(/\((\d+)\s+files?\)/);
  const parts: string[] = [];
  if (fileMatch) {
    const n = Number(fileMatch[1]);
    parts.push(`${n} ${n === 1 ? "file" : "files"} updated`);
  }
  if (raw.includes("verify failed")) {
    parts.push("checks need attention");
  } else if (raw.includes("CI passed")) {
    parts.push("all checks passed");
  } else if (raw.includes("CI running")) {
    parts.push("checks running");
  } else if (raw.includes("CI failed")) {
    parts.push("cloud check failed");
  }
  return parts.length > 0 ? parts.join(" · ") : raw;
}

export interface ProgressStep {
  id: string;
  label: string;
  state: "done" | "active" | "pending" | "attention";
}

export function getProgressSteps(status: TaskStatus): ProgressStep[] {
  const steps: ProgressStep[] = [
    { id: "understand", label: "Understand", state: "pending" },
    { id: "build", label: "Build", state: "pending" },
    { id: "verify", label: "Test & Check", state: "pending" },
    { id: "publish", label: "Publish", state: "pending" },
  ];

  switch (status) {
    case "queued":
    case "triaging":
    case "planning":
      steps[0].state = "active";
      break;
    case "needs_input":
    case "awaiting_approval":
      steps[0].state = "attention";
      break;
    case "running":
    case "swarming":
      steps[0].state = "done";
      steps[1].state = "active";
      break;
    case "verifying":
    case "watching_ci":
      steps[0].state = "done";
      steps[1].state = "done";
      steps[2].state = "active";
      break;
    case "ready":
      steps[0].state = "done";
      steps[1].state = "done";
      steps[2].state = "done";
      steps[3].state = "attention";
      break;
    case "shipping":
      steps[0].state = "done";
      steps[1].state = "done";
      steps[2].state = "done";
      steps[3].state = "active";
      break;
    case "shipped":
      steps.forEach((s) => (s.state = "done"));
      break;
    case "failed":
      steps[0].state = "done";
      steps[1].state = "attention";
      break;
    case "stopped":
      steps[0].state = "done";
      break;
    case "cancelled":
      break;
  }
  return steps;
}
