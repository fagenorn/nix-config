import { ExternalLink, Loader2 } from "lucide-react";
import type { Project } from "../types";

export function formatReleaseElapsed(startedAt?: string, nowMs: number = Date.now()): string {
  if (!startedAt) return "";
  const ts = Date.parse(startedAt);
  if (Number.isNaN(ts)) return "";
  const mins = Math.floor(Math.max(0, nowMs - ts) / 60_000);
  if (mins < 1) return "";
  if (mins < 60) return `${mins}m`;
  const hrs = Math.floor(mins / 60);
  const rem = mins % 60;
  return rem > 0 ? `${hrs}h ${rem}m` : `${hrs}h`;
}

interface Props {
  project: Project;
  isTriggering: boolean;
  clockMs: number;
  onTriggerRelease: (projectId: string) => void;
}

export function ProjectReleaseControl({
  project,
  isTriggering,
  clockMs,
  onTriggerRelease,
}: Props) {
  const relBranch = (project.release_branch || "").trim();
  const deployCmd = (project.deploy_cmd || "").trim();
  const relMode = project.release_mode || "none";
  const isBranchRelease = Boolean(relBranch) && relBranch !== project.default_branch;
  const isCommandRelease = !isBranchRelease && Boolean(deployCmd);
  if ((!isBranchRelease && !isCommandRelease) || relMode === "none") return null;

  const pending = project.release_pending_count || 0;
  const rStatus = project.release_status || "";
  const isRel = isTriggering || rStatus === "releasing";
  const detail = (project.release_detail || "").trim();
  const suppressStaleMeta = isTriggering && rStatus !== "releasing" && rStatus !== "watching_ci";
  const elapsed = suppressStaleMeta ? "" : formatReleaseElapsed(project.release_started_at, clockMs);

  if (rStatus === "healing") {
    const healBase = detail || "Auto-fixing failing checks…";
    const healLabel = elapsed ? `${healBase} · ${elapsed}` : healBase;
    const healTitle = project.release_pr_url
      ? `${project.release_error || healLabel} — Click to open on GitHub`
      : project.release_error || "Automatically fixing a failing release";
    const healBody = (
      <>
        <Loader2 className="w-3.5 h-3.5 animate-spin text-amber-400 shrink-0" />
        <span>{healLabel}</span>
        {project.release_pr_url && <ExternalLink className="w-3 h-3 text-amber-300/70 shrink-0" />}
      </>
    );
    return project.release_pr_url ? (
      <a
        href={project.release_pr_url}
        target="_blank"
        rel="noreferrer"
        className="inline-flex items-center gap-1.5 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-1.5 text-xs text-amber-200 hover:bg-amber-500/15 transition"
        title={healTitle}
      >
        {healBody}
      </a>
    ) : (
      <span
        className="inline-flex items-center gap-1.5 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-1.5 text-xs text-amber-200"
        title={healTitle}
      >
        {healBody}
      </span>
    );
  }

  if (rStatus === "deploying") {
    const deployBase = detail || "Deploying to production…";
    const deployLabel = elapsed ? `${deployBase} · ${elapsed}` : deployBase;
    const deployTitle = project.release_pr_url
      ? `${deployLabel} — Click to open live Deploy workflow run on GitHub`
      : deployLabel;
    const deployBody = (
      <>
        <Loader2 className="w-3.5 h-3.5 animate-spin text-sky-400 shrink-0" />
        <span>{deployLabel}</span>
        {project.release_pr_url && <ExternalLink className="w-3 h-3 text-sky-300/70 shrink-0" />}
      </>
    );
    return project.release_pr_url ? (
      <a
        href={project.release_pr_url}
        target="_blank"
        rel="noreferrer"
        className="inline-flex items-center gap-1.5 rounded-lg border border-sky-500/30 bg-sky-500/10 px-3 py-1.5 text-xs text-sky-200 hover:bg-sky-500/15 hover:border-sky-500/40 transition"
        title={deployTitle}
      >
        {deployBody}
      </a>
    ) : (
      <span
        className="inline-flex items-center gap-1.5 rounded-lg border border-sky-500/30 bg-sky-500/10 px-3 py-1.5 text-xs text-sky-200"
        title={deployTitle}
      >
        {deployBody}
      </span>
    );
  }

  if (rStatus === "watching_ci" || isRel) {
    const activeBase =
      (suppressStaleMeta ? "" : detail) ||
      (isCommandRelease ? "Activating update…" : "Releasing to production…");
    const activeLabel = elapsed ? `${activeBase} · ${elapsed}` : activeBase;
    const activePrUrl = suppressStaleMeta ? "" : project.release_pr_url || "";
    const activeTitle = activePrUrl
      ? `${activeLabel} — Click to open release PR on GitHub`
      : activeLabel;
    const relBody = (
      <>
        <Loader2 className="w-3.5 h-3.5 animate-spin text-emerald-400 shrink-0" />
        <span>{activeLabel}</span>
        {activePrUrl && <ExternalLink className="w-3 h-3 text-zinc-400 shrink-0" />}
      </>
    );
    return activePrUrl ? (
      <a
        href={activePrUrl}
        target="_blank"
        rel="noreferrer"
        className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs text-zinc-200 hover:bg-zinc-800 hover:border-zinc-600 transition"
        title={activeTitle}
      >
        {relBody}
      </a>
    ) : (
      <span
        className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs text-zinc-200"
        title={activeTitle}
      >
        {relBody}
      </span>
    );
  }

  if (rStatus === "batching" && pending > 0) {
    return (
      <span
        className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-800 bg-zinc-900/70 px-3 py-1.5 text-xs text-zinc-300"
        title={
          project.release_error ||
          (isCommandRelease
            ? `Waiting for active sprints to finish before running ${deployCmd}`
            : `Waiting for active sprints to finish before promoting ${project.default_branch} → ${relBranch}`)
        }
      >
        <Loader2 className="w-3 h-3 animate-spin text-zinc-400" />
        Batching {pending} {pending === 1 ? "update" : "updates"} for release…
      </span>
    );
  }

  if (pending > 0 || rStatus === "needs_attention") {
    if (rStatus === "needs_attention" && pending === 0 && project.release_pr_url) {
      return (
        <div className="inline-flex items-center gap-1.5 flex-wrap">
          <a
            href={project.release_pr_url}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-1.5 text-xs font-semibold text-rose-200 hover:bg-rose-500/20 transition"
            title={`${project.release_error || "Production deploy failed"} — Click to open failed run on GitHub`}
          >
            <span>{detail || "Deploy failed"}</span>
            <ExternalLink className="w-3 h-3 text-rose-300/80 shrink-0" />
          </a>
          <button
            type="button"
            onClick={() => onTriggerRelease(project.id)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-1.5 text-xs font-semibold text-rose-200 hover:bg-rose-500/20 transition"
            title={
              project.release_error ||
              (isBranchRelease ? `Retry promoting ${project.default_branch} to ${relBranch}` : `Retry ${deployCmd}`)
            }
          >
            Retry Release
          </button>
        </div>
      );
    }
    return (
      <button
        onClick={() => onTriggerRelease(project.id)}
        className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-semibold transition ${
          rStatus === "needs_attention"
            ? "border border-rose-500/40 bg-rose-500/10 text-rose-200 hover:bg-rose-500/20"
            : "bg-zinc-100 text-zinc-950 hover:bg-white"
        }`}
        title={
          project.release_error ||
          (isBranchRelease ? `Promote ${project.default_branch} to ${relBranch}` : `Run ${deployCmd}`)
        }
      >
        {rStatus === "needs_attention" ? "Retry Release" : pending > 0 ? `Release (${pending})` : "Release"}
      </button>
    );
  }

  if (rStatus !== "" && rStatus !== "released") {
    return (
      <span
        className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-800 bg-zinc-900/70 px-3 py-1.5 text-xs text-zinc-300"
        title={project.release_error || detail || "Checking release status…"}
      >
        <Loader2 className="w-3 h-3 animate-spin text-zinc-400" />
        {detail || "Checking release status…"}
      </span>
    );
  }

  return (
    <span
      className="rounded-lg border border-zinc-800/80 bg-zinc-950/60 px-2.5 py-1.5 text-xs text-zinc-500"
      title={
        isBranchRelease
          ? `${project.default_branch} → ${relBranch} up to date`
          : `${deployCmd} up to date`
      }
    >
      Production up to date
    </span>
  );
}
