import { useEffect, useState } from "react";
import { Check, FolderGit2, GitBranch, Globe, Loader2, Plus, Sparkles, X } from "lucide-react";
import { api } from "../api";
import type { BackendStatus, Project, ScannedRepo, StackTemplate } from "../types";

interface Props {
  backends: BackendStatus[];
  templates: Record<string, StackTemplate>;
  onClose: () => void;
  onAdded: (project: Project, taskId?: string) => void;
}

export function ProjectModal({ backends, templates, onClose, onAdded }: Props) {
  const [tab, setTab] = useState<"local" | "clone" | "bootstrap">("local");
  const [repos, setRepos] = useState<ScannedRepo[]>([]);
  const [scanning, setScanning] = useState(true);
  const [customPath, setCustomPath] = useState("");
  const [cloneRepo, setCloneRepo] = useState("");
  const [cloneName, setCloneName] = useState("");

  // Bootstrap new project fields
  const [newName, setNewName] = useState("");
  const [newDesc, setNewDesc] = useState("");
  const [newTemplate, setNewTemplate] = useState("web-react");
  const [createGh, setCreateGh] = useState(false);
  const [ghOrg, setGhOrg] = useState("");
  const [shipMode, setShipMode] = useState<"manual" | "auto_merge" | "auto_pr" | "pr">("auto_merge");
  const [backend, setBackend] = useState("agy");

  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    api.scanRepos()
      .then((res) => setRepos(res.repos))
      .catch(() => {})
      .finally(() => setScanning(false));
  }, []);

  async function addLocal(path: string, name = "") {
    setBusy(true);
    setError("");
    try {
      const res = await api.onboardProject({ path, name, default_backend: backend });
      onAdded(res.project);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Failed to add project");
    } finally {
      setBusy(false);
    }
  }

  async function doClone() {
    if (!cloneRepo.trim()) return;
    setBusy(true);
    setError("");
    try {
      const res = await api.cloneProject({
        repo: cloneRepo.trim(),
        name: cloneName.trim(),
        default_backend: backend,
      });
      onAdded(res.project);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Clone failed");
    } finally {
      setBusy(false);
    }
  }

  async function doBootstrap() {
    if (!newName.trim()) return;
    setBusy(true);
    setError("");
    try {
      const res = await api.bootstrapProject({
        name: newName.trim(),
        description: newDesc.trim(),
        template: newTemplate,
        create_github_repo: createGh,
        github_org: ghOrg.trim(),
        ship_mode: shipMode,
        default_backend: backend,
      });
      onAdded(res.project, res.task?.id);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Bootstrap failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-xs p-4" onClick={onClose}>
      <div
        className="w-full max-w-2xl rounded-2xl border border-zinc-800 bg-[#111114] shadow-2xl overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between border-b border-zinc-800 px-5 py-4">
          <h2 className="text-base font-semibold text-zinc-100">Add or Bootstrap Project</h2>
          <button onClick={onClose} className="rounded-lg p-1 text-zinc-500 hover:text-zinc-200 hover:bg-zinc-800">
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Tabs */}
        <div className="flex border-b border-zinc-800 px-5 gap-1 bg-zinc-950/40">
          {[
            { id: "local" as const, label: "Local Folder", icon: FolderGit2 },
            { id: "clone" as const, label: "Clone GitHub", icon: Globe },
            { id: "bootstrap" as const, label: "Bootstrap New Project", icon: Sparkles },
          ].map((t) => {
            const Icon = t.icon;
            return (
              <button
                key={t.id}
                onClick={() => {
                  setTab(t.id);
                  setError("");
                }}
                className={`inline-flex items-center gap-1.5 px-3 py-2.5 text-xs font-medium border-b-2 transition ${
                  tab === t.id
                    ? "border-emerald-400 text-zinc-100"
                    : "border-transparent text-zinc-500 hover:text-zinc-300"
                }`}
              >
                <Icon className="w-3.5 h-3.5" />
                {t.label}
              </button>
            );
          })}
        </div>

        <div className="p-5 space-y-4 max-h-[75vh] overflow-y-auto">
          {error && (
            <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
              {error}
            </div>
          )}

          {tab === "local" && (
            <div className="space-y-4">
              <div className="space-y-1.5">
                <label className="text-xs font-medium text-zinc-400">Any local folder path</label>
                <div className="flex gap-2">
                  <input
                    type="text"
                    value={customPath}
                    onChange={(e) => setCustomPath(e.target.value)}
                    placeholder="/Users/anis/Projects/my-app"
                    className="flex-1 rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-2 text-sm text-zinc-100 placeholder-zinc-600 focus:outline-none focus:border-zinc-600 font-mono"
                  />
                  <button
                    onClick={() => addLocal(customPath)}
                    disabled={!customPath.trim() || busy}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-500 px-4 py-2 text-xs font-semibold text-zinc-950 hover:bg-emerald-400 disabled:opacity-40"
                  >
                    {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Plus className="w-3.5 h-3.5" />}
                    Add
                  </button>
                </div>
              </div>

              <div className="space-y-2">
                <div className="text-xs font-medium text-zinc-400">Discovered repositories on this machine</div>
                {scanning ? (
                  <div className="text-xs text-zinc-500 py-4 flex items-center gap-2">
                    <Loader2 className="w-3.5 h-3.5 animate-spin" /> Scanning ~/Projects and ~/tmp...
                  </div>
                ) : repos.length === 0 ? (
                  <div className="text-xs text-zinc-500 py-3">No local git repos found in ~/Projects or ~/tmp.</div>
                ) : (
                  <div className="divide-y divide-zinc-800/80 rounded-xl border border-zinc-800 bg-zinc-950/50">
                    {repos.map((r) => (
                      <div key={r.path} className="flex items-center justify-between gap-3 px-3.5 py-2.5">
                        <div className="min-w-0">
                          <div className="flex items-center gap-2">
                            <span className="text-sm font-medium text-zinc-100">{r.name}</span>
                            <span className="rounded bg-zinc-800 px-1.5 py-0.5 text-[10px] text-zinc-400">{r.stack}</span>
                            <span className="inline-flex items-center gap-1 text-[11px] font-mono text-zinc-500">
                              <GitBranch className="w-3 h-3" /> {r.default_branch}
                            </span>
                          </div>
                          <div className="text-[11px] font-mono text-zinc-500 truncate">{r.path}</div>
                        </div>
                        {r.already_added ? (
                          <span className="inline-flex items-center gap-1 text-xs text-emerald-400 shrink-0">
                            <Check className="w-3.5 h-3.5" /> Added
                          </span>
                        ) : (
                          <button
                            onClick={() => addLocal(r.path, r.name)}
                            disabled={busy}
                            className="rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1 text-xs font-medium text-zinc-200 hover:bg-zinc-800 shrink-0"
                          >
                            Onboard
                          </button>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          )}

          {tab === "clone" && (
            <div className="space-y-3.5">
              <div className="space-y-1.5">
                <label className="text-xs font-medium text-zinc-400">GitHub Repo (`owner/repo` or git URL)</label>
                <input
                  type="text"
                  value={cloneRepo}
                  onChange={(e) => setCloneRepo(e.target.value)}
                  placeholder="elevenyellow/new-service"
                  className="w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-2 text-sm text-zinc-100 placeholder-zinc-600 focus:outline-none focus:border-zinc-600 font-mono"
                />
              </div>
              <div className="space-y-1.5">
                <label className="text-xs font-medium text-zinc-400">Display Name (optional)</label>
                <input
                  type="text"
                  value={cloneName}
                  onChange={(e) => setCloneName(e.target.value)}
                  placeholder="Auto from repo name"
                  className="w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-2 text-sm text-zinc-100 placeholder-zinc-600 focus:outline-none focus:border-zinc-600"
                />
              </div>
              <p className="text-xs text-zinc-500">
                Clones directly into <span className="font-mono text-zinc-400">~/Projects/</span>, auto-detects stack and test commands, ready immediately.
              </p>
              <button
                onClick={doClone}
                disabled={!cloneRepo.trim() || busy}
                className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-500 px-4 py-2 text-xs font-semibold text-zinc-950 hover:bg-emerald-400 disabled:opacity-40"
              >
                {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Globe className="w-3.5 h-3.5" />}
                Clone & Onboard
              </button>
            </div>
          )}

          {tab === "bootstrap" && (
            <div className="space-y-3.5">
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div className="space-y-1.5">
                  <label className="text-xs font-medium text-zinc-400">Project Name</label>
                  <input
                    type="text"
                    value={newName}
                    onChange={(e) => setNewName(e.target.value)}
                    placeholder="invoice-bot"
                    className="w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-2 text-sm text-zinc-100 placeholder-zinc-600 focus:outline-none focus:border-zinc-600 font-mono"
                  />
                </div>
                <div className="space-y-1.5">
                  <label className="text-xs font-medium text-zinc-400">Stack Preset</label>
                  <select
                    value={newTemplate}
                    onChange={(e) => setNewTemplate(e.target.value)}
                    className="w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-2 text-sm text-zinc-100 focus:outline-none focus:border-zinc-600"
                  >
                    {Object.entries(templates).map(([k, v]) => (
                      <option key={k} value={k}>
                        {v.label}
                      </option>
                    ))}
                  </select>
                </div>
              </div>

              <div className="space-y-1.5">
                <label className="text-xs font-medium text-zinc-400">What should this project do? (Kicks off initial build automatically)</label>
                <textarea
                  value={newDesc}
                  onChange={(e) => setNewDesc(e.target.value)}
                  rows={3}
                  placeholder="Describe the app, API, features, and styling you want. The agent will scaffold and build v1 immediately..."
                  className="w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-2 text-sm text-zinc-100 placeholder-zinc-600 focus:outline-none focus:border-zinc-600"
                />
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div className="space-y-1.5">
                  <label className="text-xs font-medium text-zinc-400">Default Agent Backend</label>
                  <select
                    value={backend}
                    onChange={(e) => setBackend(e.target.value)}
                    className="w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-2 text-sm text-zinc-100"
                  >
                    {backends.map((b) => (
                      <option key={b.id} value={b.id}>
                        {b.label}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="space-y-1.5">
                  <label className="text-xs font-medium text-zinc-400">Ship Mode</label>
                  <select
                    value={shipMode}
                    onChange={(e) => setShipMode(e.target.value as "manual" | "auto_merge" | "auto_pr" | "pr")}
                    className="w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-2 text-sm text-zinc-100"
                  >
                    <option value="auto_merge">Auto-Ship (merge & push when green)</option>
                    <option value="auto_pr">Auto-PR (PR → watch CI → auto-merge)</option>
                    <option value="pr">Open GitHub PR (manual merge)</option>
                    <option value="manual">Manual 1-click Ship</option>
                  </select>
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-3 pt-1">
                <label className="inline-flex items-center gap-2 text-xs text-zinc-300 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={createGh}
                    onChange={(e) => setCreateGh(e.target.checked)}
                    className="rounded border-zinc-700 bg-zinc-900 accent-emerald-500"
                  />
                  Also create private GitHub repo via `gh`
                </label>
                {createGh && (
                  <input
                    type="text"
                    value={ghOrg}
                    onChange={(e) => setGhOrg(e.target.value)}
                    placeholder="GitHub org (optional, e.g. elevenyellow)"
                    className="rounded-lg border border-zinc-800 bg-zinc-950 px-2.5 py-1 text-xs text-zinc-200 placeholder-zinc-600"
                  />
                )}
              </div>

              <button
                onClick={doBootstrap}
                disabled={!newName.trim() || busy}
                className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-500 px-4 py-2 text-xs font-semibold text-zinc-950 hover:bg-emerald-400 disabled:opacity-40"
              >
                {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />}
                Create Project & Start Building
              </button>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
