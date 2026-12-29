import {
  AlertCircle,
  Ban,
  Check,
  CircleDashed,
  GitMerge,
  HelpCircle,
  Loader2,
  Pause,
  Sparkles,
} from "lucide-react";
import type { TaskStatus } from "../types";

export const ACTIVE_STATUSES: TaskStatus[] = [
  "queued",
  "triaging",
  "planning",
  "swarming",
  "running",
  "verifying",
  "watching_ci",
  "shipping",
];

export const LIVE_AGENT_STATUSES: TaskStatus[] = [
  "queued",
  "triaging",
  "planning",
  "running",
  "verifying",
  "watching_ci",
  "shipping",
];

export const NEEDS_YOU_STATUSES: TaskStatus[] = ["needs_input", "awaiting_approval"];

export const ARCHIVABLE_STATUSES: TaskStatus[] = ["shipped", "failed", "stopped", "cancelled"];

const STATUS_META: Record<
  TaskStatus,
  { label: string; cls: string; spin?: boolean; icon: typeof Loader2 }
> = {
  queued: { label: "Waiting", cls: "bg-zinc-900 text-zinc-400 border-zinc-800", icon: CircleDashed },
  triaging: { label: "Understanding", cls: "bg-zinc-900 text-zinc-300 border-zinc-800", spin: true, icon: Loader2 },
  needs_input: { label: "Needs answer", cls: "bg-amber-500/10 text-amber-300 border-amber-500/25", icon: HelpCircle },
  planning: { label: "Planning", cls: "bg-zinc-900 text-zinc-300 border-zinc-800", spin: true, icon: Loader2 },
  awaiting_approval: { label: "Review plan", cls: "bg-amber-500/10 text-amber-300 border-amber-500/25", icon: Sparkles },
  swarming: { label: "In parallel", cls: "bg-zinc-900 text-zinc-200 border-zinc-700", spin: true, icon: Loader2 },
  running: { label: "Building", cls: "bg-zinc-900 text-zinc-200 border-zinc-700", spin: true, icon: Loader2 },
  verifying: { label: "Testing", cls: "bg-zinc-900 text-zinc-300 border-zinc-800", spin: true, icon: Loader2 },
  watching_ci: { label: "Final checks", cls: "bg-zinc-900 text-zinc-300 border-zinc-800", spin: true, icon: Loader2 },
  ready: { label: "Ready", cls: "bg-emerald-500/10 text-emerald-300 border-emerald-500/25", icon: Check },
  shipping: { label: "Publishing", cls: "bg-zinc-900 text-emerald-300 border-emerald-500/25", spin: true, icon: Loader2 },
  shipped: { label: "Published", cls: "bg-zinc-900/60 text-zinc-400 border-zinc-800/80", icon: GitMerge },
  failed: { label: "Needs attention", cls: "bg-rose-500/10 text-rose-300 border-rose-500/25", icon: AlertCircle },
  stopped: { label: "Paused", cls: "bg-zinc-900/60 text-zinc-500 border-zinc-800/80", icon: Pause },
  cancelled: { label: "Cancelled", cls: "bg-zinc-900/60 text-zinc-500 border-zinc-800/80", icon: Ban },
};

export function StatusBadge({ status, compact = false }: { status: TaskStatus; compact?: boolean }) {
  const m = STATUS_META[status] || STATUS_META.queued;
  const Icon = m.icon;
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-md border font-medium whitespace-nowrap ${
        compact ? "px-1.5 py-0.5 text-[11px]" : "px-2 py-0.5 text-xs"
      } ${m.cls}`}
    >
      <Icon className={`w-3 h-3 ${m.spin ? "animate-spin text-zinc-400" : ""}`} />
      {m.label}
    </span>
  );
}

export function StatusDot({ status }: { status: TaskStatus }) {
  if (NEEDS_YOU_STATUSES.includes(status)) {
    return <span className="w-1.5 h-1.5 rounded-full bg-amber-400 shrink-0" />;
  }
  if (ACTIVE_STATUSES.includes(status)) {
    return <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse shrink-0" />;
  }
  if (status === "ready") {
    return <span className="w-1.5 h-1.5 rounded-full bg-emerald-400/80 shrink-0" />;
  }
  if (status === "shipped") {
    return <span className="w-1.5 h-1.5 rounded-full bg-zinc-500 shrink-0" />;
  }
  if (status === "failed") {
    return <span className="w-1.5 h-1.5 rounded-full bg-rose-400 shrink-0" />;
  }
  return <span className="w-1.5 h-1.5 rounded-full bg-zinc-700 shrink-0" />;
}

export function timeAgo(iso?: string): string {
  if (!iso) return "";
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return "";
  const sec = Math.max(0, Math.floor((Date.now() - ts) / 1000));
  if (sec < 10) return "just now";
  if (sec < 60) return `${sec}s ago`;
  const min = Math.floor(sec / 60);
  if (min < 60) return `${min}m ago`;
  const hr = Math.floor(min / 60);
  if (hr < 24) return `${hr}h ago`;
  return `${Math.floor(hr / 24)}d ago`;
}

export function formatTokens(n: number): string {
  if (!n) return "0";
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}k`;
  return String(n);
}
