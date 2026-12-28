import { useEffect, useState } from "react";
import { FolderGit2, MessageSquare, Plus, Search, Settings as SettingsIcon, Terminal } from "lucide-react";
import type { Project, Task } from "../types";
import { StarterBadge } from "./StarterBadge";
import { StatusDot } from "./StatusBadge";
import { matchesStarterSearch } from "./starter";

interface Props {
  projects: Project[];
  tasks: Task[];
  currentActor: string;
  onClose: () => void;
  onSelectProject: (id: string) => void;
  onSelectTask: (id: string) => void;
  onOpenQuickAsk: (initialQuestion?: string) => void;
  onOpenNewProject: () => void;
  onOpenSettings: () => void;
}

export function CommandPalette({
  projects,
  tasks,
  currentActor,
  onClose,
  onSelectProject,
  onSelectTask,
  onOpenQuickAsk,
  onOpenNewProject,
  onOpenSettings,
}: Props) {
  const [q, setQ] = useState("");
  const needle = q.trim().toLowerCase();

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const matchedProjects = projects.filter(
    (p) => !needle || p.name.toLowerCase().includes(needle) || p.stack.toLowerCase().includes(needle)
  );
  const matchedTasks = tasks
    .filter(
      (t) =>
        !needle ||
        t.title.toLowerCase().includes(needle) ||
        (t.project_name || "").toLowerCase().includes(needle) ||
        matchesStarterSearch(needle, t.created_by, currentActor)
    )
    .slice(0, 8);

  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center bg-black/70 backdrop-blur-xs pt-[12vh] p-4" onClick={onClose}>
      <div
        className="w-full max-w-xl rounded-2xl border border-zinc-800 bg-[#111114] shadow-2xl overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center gap-2.5 border-b border-zinc-800 px-4 py-3">
          <Search className="w-4 h-4 text-zinc-500" />
          <input
            autoFocus
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="Jump to project, task, or action..."
            className="flex-1 bg-transparent text-sm text-zinc-100 placeholder-zinc-500 focus:outline-none"
          />
          <kbd className="rounded border border-zinc-800 bg-zinc-900 px-1.5 py-0.5 text-[10px] text-zinc-500 font-mono">
            ESC
          </kbd>
        </div>

        <div className="max-h-[55vh] overflow-y-auto p-2 space-y-2">
          <div className="space-y-0.5">
            <div className="px-2.5 py-1 text-[10px] font-semibold uppercase tracking-wider text-zinc-500">
              Quick Actions
            </div>
            {projects.length > 0 && (
              <button
                onClick={() => {
                  const text = q.trim();
                  onClose();
                  onOpenQuickAsk(text || undefined);
                }}
                className="w-full flex items-center justify-between gap-2.5 rounded-lg px-2.5 py-2 text-xs text-zinc-200 hover:bg-zinc-800/80"
              >
                <span className="inline-flex items-center gap-2.5 min-w-0">
                  <MessageSquare className="w-3.5 h-3.5 text-zinc-300 shrink-0" />
                  <span className="truncate">
                    {q.trim() ? `Quick Ask: "${q.trim()}"` : "Quick Ask (read-only codebase & live Q&A)"}
                  </span>
                </span>
                <span className="text-[10px] font-mono text-zinc-500 shrink-0">read-only</span>
              </button>
            )}
            <button
              onClick={() => {
                onClose();
                onOpenNewProject();
              }}
              className="w-full flex items-center gap-2.5 rounded-lg px-2.5 py-2 text-xs text-zinc-200 hover:bg-zinc-800/80"
            >
              <Plus className="w-3.5 h-3.5 text-emerald-400" /> Onboard or Bootstrap New Project
            </button>
            <button
              onClick={() => {
                onClose();
                onOpenSettings();
              }}
              className="w-full flex items-center gap-2.5 rounded-lg px-2.5 py-2 text-xs text-zinc-200 hover:bg-zinc-800/80"
            >
              <SettingsIcon className="w-3.5 h-3.5 text-zinc-400" /> Settings & Backends (agy, claude, codex)
            </button>
          </div>

          {matchedProjects.length > 0 && (
            <div className="space-y-0.5">
              <div className="px-2.5 py-1 text-[10px] font-semibold uppercase tracking-wider text-zinc-500">
                Projects
              </div>
              {matchedProjects.map((p) => (
                <button
                  key={p.id}
                  onClick={() => {
                    onClose();
                    onSelectProject(p.id);
                  }}
                  className="w-full flex items-center justify-between rounded-lg px-2.5 py-2 text-xs text-zinc-200 hover:bg-zinc-800/80"
                >
                  <span className="inline-flex items-center gap-2">
                    <FolderGit2 className="w-3.5 h-3.5 text-zinc-400" />
                    {p.name}
                  </span>
                  <span className="text-[11px] text-zinc-500">{p.stack}</span>
                </button>
              ))}
            </div>
          )}

          {matchedTasks.length > 0 && (
            <div className="space-y-0.5">
              <div className="px-2.5 py-1 text-[10px] font-semibold uppercase tracking-wider text-zinc-500">
                Tasks
              </div>
              {matchedTasks.map((t) => (
                <button
                  key={t.id}
                  onClick={() => {
                    onClose();
                    onSelectTask(t.id);
                  }}
                  className="w-full flex items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-xs text-zinc-200 hover:bg-zinc-800/80"
                >
                  <span className="inline-flex items-center gap-2 min-w-0">
                    <StatusDot status={t.status} />
                    <span className="truncate">{t.title}</span>
                  </span>
                  <span className="inline-flex items-center gap-2 shrink-0">
                    <StarterBadge
                      createdBy={t.created_by}
                      currentActor={currentActor}
                      variant="compact"
                    />
                    <span className="text-[11px] text-zinc-500">{t.project_name}</span>
                  </span>
                </button>
              ))}
            </div>
          )}

          {matchedProjects.length === 0 && matchedTasks.length === 0 && (
            <div className="py-6 text-center text-xs text-zinc-500 flex items-center justify-center gap-2">
              <Terminal className="w-3.5 h-3.5" /> No matches for "{q}"
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
