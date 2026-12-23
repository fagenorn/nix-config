import type { Message, Task, TaskStatus, ToolEvent } from "../types";

export interface ExecutiveSummary {
  headline: string;
  highlights: string[];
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

function truncateSentence(text: string, maxLen = 135): string {
  const clean = stripMarkdownNoise(text);
  if (clean.length <= maxLen) return clean;
  // Prefer stopping cleanly at the first sentence boundary if long
  const firstPeriod = clean.indexOf(". ");
  if (firstPeriod > 30 && firstPeriod <= maxLen) {
    return clean.slice(0, firstPeriod + 1);
  }
  return `${clean.slice(0, maxLen).trimEnd()}…`;
}

/**
 * Extract a concise, layman-friendly Executive Summary from either an explicit
 * ```summary JSON block or by distilling legacy verbose markdown updates.
 */
export function extractExecutiveSummary(messages: Message[], task: Task): ExecutiveSummary | null {
  const assistantMsgs = messages.filter((m) => m.role === "assistant" && m.content.trim());
  if (assistantMsgs.length === 0) return null;

  // 1. Check for explicit structured ```summary JSON block (newest first)
  for (let i = assistantMsgs.length - 1; i >= 0; i--) {
    const content = assistantMsgs[i].content;
    const match = content.match(/```summary\s*(\{[\s\S]*?\})\s*```/);
    if (match) {
      try {
        const parsed = JSON.parse(match[1]) as {
          headline?: string;
          highlights?: string[];
          verified?: string;
        };
        if (parsed.headline) {
          return {
            headline: stripMarkdownNoise(parsed.headline),
            highlights: (parsed.highlights || [])
              .filter((x): x is string => typeof x === "string" && x.trim().length > 0)
              .slice(0, 4)
              .map((x) => stripMarkdownNoise(x)),
            verified: parsed.verified ? stripMarkdownNoise(parsed.verified) : "",
            structured: true,
          };
        }
      } catch {
        // fall through to heuristic distillation
      }
    }
  }

  // 2. Fallback distillation for existing/older tasks without ```summary block
  const latest = assistantMsgs[assistantMsgs.length - 1].content
    .replace(/```[\s\S]*?```/g, "")
    .trim();
  const lines = latest.split("\n").map((l) => l.trim()).filter(Boolean);

  const bulletHighlights: string[] = [];
  for (const ln of lines) {
    if (/^[-*]\s+/.test(ln)) {
      const raw = ln.replace(/^[-*]\s+/, "");
      // Prefer bold lead-in + short summary, stripped of file:// paths
      const boldLead = raw.match(/^\*\*([^*]+)\*\*\s*(.*)$/);
      if (boldLead) {
        const lead = boldLead[1].replace(/:$/, "").trim();
        const rest = truncateSentence(boldLead[2], 95);
        bulletHighlights.push(rest ? `${lead} — ${rest}` : lead);
      } else {
        bulletHighlights.push(truncateSentence(raw, 125));
      }
    }
    if (bulletHighlights.length >= 4) break;
  }

  // Build calm headline
  let headline = "";
  const firstProse = lines.find((l) => !l.startsWith("#") && !/^[-*]\s+/.test(l) && !/^\d+\.\s+/.test(l));
  if (firstProse && firstProse.length > 20) {
    headline = truncateSentence(firstProse, 140);
  } else if (bulletHighlights.length > 0) {
    headline = task.status === "shipped"
      ? `Completed and published: ${task.title}`
      : task.status === "ready"
      ? `Completed and ready to publish: ${task.title}`
      : task.title;
  } else {
    headline = task.title;
  }

  const verified =
    task.status === "shipped"
      ? "Verified and published cleanly."
      : task.error
      ? "Checks reported an issue — see details below."
      : task.status === "ready"
      ? "Build and verification checks completed."
      : "";

  return {
    headline,
    highlights: bulletHighlights,
    verified,
    structured: false,
  };
}

function basename(path: string): string {
  const clean = path.replace(/\\/g, "/").replace(/\/+$/, "");
  const parts = clean.split("/").filter(Boolean);
  return parts[parts.length - 1] || path;
}

/**
 * Translate raw agent tool calls into calm, plain-English activity lines
 * readable by both business stakeholders and engineers.
 */
export function humanizeTool(tool: ToolEvent): string {
  const name = (tool.name || "").toLowerCase();
  const p = tool.parameters || {};
  const cmd = String(p.CommandLine || p.command || p.cmd || "").trim();
  const file = String(p.Path || p.file_path || p.path || p.TargetFile || p.target || "").trim();
  const query = String(p.query || p.Query || p.pattern || p.Pattern || "").trim();

  if (name === "verify" || name === "verify-after-rebase") {
    return "Running automated quality & test checks";
  }
  if (name === "deploy") {
    return "Deploying updates";
  }

  if (name.includes("read") || name.includes("view") || name === "cat") {
    return file ? `Reviewing ${basename(file)}` : "Reviewing project files";
  }
  if (name.includes("edit") || name.includes("replace") || name.includes("patch")) {
    return file ? `Updating ${basename(file)}` : "Updating code";
  }
  if (name.includes("write") || name.includes("create")) {
    return file ? `Creating ${basename(file)}` : "Creating files";
  }
  if (name.includes("grep") || name.includes("find") || name.includes("search") || name.includes("list")) {
    if (query) return `Searching for "${query.slice(0, 36)}"`;
    return "Exploring the codebase";
  }
  if (name.includes("web") || name.includes("fetch") || name.includes("browser")) {
    return "Checking documentation & live preview";
  }

  if (cmd) {
    const low = cmd.toLowerCase();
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
    if (low.includes("git ") || low.includes("gh ")) {
      return "Checking project history & pull requests";
    }
    if (low.includes("install") || low.includes("restore") || low.includes("npm") || low.includes("pnpm")) {
      return "Preparing dependencies";
    }
    return "Running project command";
  }

  return "Working on your request";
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
      return "Drafting an approach…";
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
  }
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
  }
  return steps;
}
