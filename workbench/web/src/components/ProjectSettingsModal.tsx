import { useState } from "react";
import { Loader2, Save, Trash2, X } from "lucide-react";
import { api } from "../api";
import type { BackendStatus, Project } from "../types";

interface Props {
  project: Project;
  backends: BackendStatus[];
  onClose: () => void;
  onUpdated: () => void;
  onDeleted: () => void;
}

export function ProjectSettingsModal({ project, backends, onClose, onUpdated, onDeleted }: Props) {
  const [name, setName] = useState(project.name);
  const [defaultBranch, setDefaultBranch] = useState(project.default_branch);
  const [verifyCmd, setVerifyCmd] = useState(project.verify_cmd);
  const [deployCmd, setDeployCmd] = useState(project.deploy_cmd);
  const [shipMode, setShipMode] = useState<Project["ship_mode"]>(project.ship_mode);
  const [releaseBranch, setReleaseBranch] = useState(project.release_branch || "");
  const [releaseMode, setReleaseMode] = useState<"auto" | "manual" | "none">(project.release_mode || "none");
  const [defaultBackend, setDefaultBackend] = useState(project.default_backend);
  const [defaultModel, setDefaultModel] = useState(project.default_model);
  const [instructions, setInstructions] = useState(project.instructions);
  const [saving, setSaving] = useState(false);

  const selectedBackend = backends.find((b) => b.id === (defaultBackend || "agy"));
  const cleanRelBranch = releaseBranch.trim();
  const cleanDefBranch = defaultBranch.trim() || "main";
  const cleanDeployCmd = deployCmd.trim();
  const isBranchRelease = Boolean(cleanRelBranch) && cleanRelBranch !== cleanDefBranch;
  const isCommandRelease = !isBranchRelease && Boolean(cleanDeployCmd);
  const hasReleaseTarget = isBranchRelease || isCommandRelease;

  async function save() {
    setSaving(true);
    try {
      await api.updateProject(project.id, {
        name,
        default_branch: cleanDefBranch,
        verify_cmd: verifyCmd,
        deploy_cmd: cleanDeployCmd,
        ship_mode: shipMode,
        release_branch: cleanRelBranch,
        release_mode: hasReleaseTarget ? releaseMode : "none",
        default_backend: defaultBackend,
        default_model: defaultModel,
        instructions,
      });
      onUpdated();
      onClose();
    } finally {
      setSaving(false);
    }
  }

  async function remove() {
    if (!confirm(`Remove "${project.name}" from Swarm? (Files on disk will NOT be deleted)`)) return;
    await api.deleteProject(project.id);
    onDeleted();
    onClose();
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-xs p-4" onClick={onClose}>
      <div
        className="w-full max-w-xl rounded-2xl border border-zinc-800 bg-[#111114] shadow-2xl overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between border-b border-zinc-800 px-5 py-4">
          <div>
            <h2 className="text-base font-semibold text-zinc-100">Project Settings — {project.name}</h2>
            <p className="text-xs font-mono text-zinc-500 mt-0.5">{project.path}</p>
          </div>
          <button onClick={onClose} className="rounded-lg p-1 text-zinc-500 hover:text-zinc-200 hover:bg-zinc-800">
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-5 space-y-3.5 max-h-[75vh] overflow-y-auto">
          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1">
              <label className="text-xs font-medium text-zinc-400">Name</label>
              <input
                value={name}
                onChange={(e) => setName(e.target.value)}
                className="w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-1.5 text-sm text-zinc-100"
              />
            </div>
            <div className="space-y-1">
              <label className="text-xs font-medium text-zinc-400">Integration Branch</label>
              <input
                value={defaultBranch}
                onChange={(e) => setDefaultBranch(e.target.value)}
                className="w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-1.5 text-sm text-zinc-100 font-mono"
              />
            </div>
          </div>

          <div className="space-y-1">
            <label className="text-xs font-medium text-zinc-400">Ship Mode</label>
            <select
              value={shipMode}
              onChange={(e) => setShipMode(e.target.value as Project["ship_mode"])}
              className="w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-1.5 text-sm text-zinc-100"
            >
              <option value="auto_merge">Auto-Ship (merge, push & deploy immediately when verified)</option>
              <option value="auto_pr">Auto-PR (PR → watch CI → self-heal → auto-merge)</option>
              <option value="pr">Open GitHub PR (wait for manual merge)</option>
              <option value="manual">Manual 1-click Ship (pause in Ready)</option>
            </select>
          </div>

          <div className="space-y-1">
            <label className="text-xs font-medium text-zinc-400">Fast Local Verify Command (leave blank to skip)</label>
            <input
              value={verifyCmd}
              onChange={(e) => setVerifyCmd(e.target.value)}
              placeholder="e.g. pytest -q  or  npm run build  or  dotnet test"
              className="w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-1.5 text-sm text-zinc-100 font-mono placeholder-zinc-600"
            />
          </div>

          <div className="rounded-xl border border-zinc-800/90 bg-zinc-950/50 p-3.5 space-y-3">
            <div className="flex items-center justify-between gap-2 flex-wrap">
              <span className="text-xs font-semibold text-zinc-200">Production Release</span>
              <span className="rounded-md border border-zinc-800 bg-zinc-900 px-2 py-0.5 text-[11px] font-mono text-zinc-400">
                {isBranchRelease
                  ? `Branch: ${cleanDefBranch} → ${cleanRelBranch}`
                  : isCommandRelease
                  ? `Command: ${cleanDeployCmd}`
                  : "Not configured"}
              </span>
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1">
                <label className="text-xs font-medium text-zinc-400">Release Branch</label>
                <input
                  value={releaseBranch}
                  onChange={(e) => setReleaseBranch(e.target.value)}
                  placeholder="e.g. main (blank for command)"
                  className="w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-1.5 text-sm text-zinc-100 font-mono placeholder-zinc-600"
                />
              </div>
              <div className="space-y-1">
                <label className="text-xs font-medium text-zinc-400">Release Cadence</label>
                <select
                  value={hasReleaseTarget ? releaseMode : "none"}
                  onChange={(e) => setReleaseMode(e.target.value as "auto" | "manual" | "none")}
                  disabled={!hasReleaseTarget}
                  className="w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-1.5 text-sm text-zinc-100 disabled:opacity-40"
                >
                  <option value="auto">Auto (smart batching)</option>
                  <option value="manual">Manual (1-click)</option>
                  <option value="none">Off</option>
                </select>
              </div>
            </div>

            <div className="space-y-1">
              <label className="text-xs font-medium text-zinc-400">Deploy / Release Command</label>
              <input
                value={deployCmd}
                onChange={(e) => setDeployCmd(e.target.value)}
                placeholder="e.g. just switch  or  just release  or  fly deploy"
                className="w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-1.5 text-sm text-zinc-100 font-mono placeholder-zinc-600"
              />
              <p className="text-[11px] text-zinc-500">
                {isBranchRelease
                  ? "Branch promotion takes priority while Release Branch is set; clear it to release via command."
                  : isCommandRelease && releaseMode !== "none"
                  ? "Runs detached via Release Manager after sprints finish (fleet-wide drain for self-restarting hosts)."
                  : isCommandRelease
                  ? "With Release Cadence set to Off, this command runs immediately after each Ship."
                  : "Configure either a Release Branch (e.g. dev → main) or a Deploy Command (e.g. just switch)."}
              </p>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1">
              <label className="text-xs font-medium text-zinc-400">Default Backend</label>
              <select
                value={defaultBackend}
                onChange={(e) => {
                  setDefaultBackend(e.target.value);
                  setDefaultModel("");
                }}
                className="w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-1.5 text-sm text-zinc-100"
              >
                <option value="">Use Global Default</option>
                {backends.map((b) => (
                  <option key={b.id} value={b.id}>
                    {b.label}
                  </option>
                ))}
              </select>
            </div>
            <div className="space-y-1">
              <label className="text-xs font-medium text-zinc-400">Default Model</label>
              <select
                value={defaultModel}
                onChange={(e) => setDefaultModel(e.target.value)}
                className="w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-1.5 text-sm text-zinc-100"
              >
                <option value="">Use Default</option>
                {(selectedBackend?.models || []).map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.label}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div className="space-y-1">
            <label className="text-xs font-medium text-zinc-400">Project Notes / Context (injected into prompts)</label>
            <textarea
              value={instructions}
              onChange={(e) => setInstructions(e.target.value)}
              rows={3}
              placeholder="Any short project-specific guidance..."
              className="w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-2 text-sm text-zinc-100 placeholder-zinc-600"
            />
          </div>
        </div>

        <div className="flex items-center justify-between border-t border-zinc-800 px-5 py-3 bg-zinc-950/50">
          <button
            onClick={remove}
            className="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium text-rose-400 hover:bg-rose-500/10"
          >
            <Trash2 className="w-3.5 h-3.5" /> Remove Project
          </button>
          <button
            onClick={save}
            disabled={saving}
            className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-500 px-4 py-1.5 text-xs font-semibold text-zinc-950 hover:bg-emerald-400"
          >
            {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Save className="w-3.5 h-3.5" />}
            Save Settings
          </button>
        </div>
      </div>
    </div>
  );
}
