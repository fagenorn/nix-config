import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Archive,
  ArchiveRestore,
  BarChart3,
  Bell,
  ChevronDown,
  ChevronRight,
  Command,
  ExternalLink,
  FolderGit2,
  GitBranch,
  HelpCircle,
  Layers,
  Loader2,
  Menu,
  Plus,
  RefreshCw,
  Search,
  Settings as SettingsIcon,
  SlidersHorizontal,
  Sparkles,
  Wifi,
  WifiOff,
  X,
} from "lucide-react";
import { api } from "./api";
import { CommandPalette } from "./components/CommandPalette";
import { formatResetCountdown, InsightsView } from "./components/InsightsView";
import { LiveSwarmDeck } from "./components/LiveSwarmDeck";
import { ProjectModal } from "./components/ProjectModal";
import { ProjectSettingsModal } from "./components/ProjectSettingsModal";
import { QuickAskDrawer } from "./components/QuickAskDrawer";
import { SettingsView } from "./components/SettingsView";
import { SwarmLogo } from "./components/SwarmLogo";
import {
  ACTIVE_STATUSES,
  LIVE_AGENT_STATUSES,
  NEEDS_YOU_STATUSES,
  StatusBadge,
  StatusDot,
  timeAgo,
} from "./components/StatusBadge";
import { TaskComposer } from "./components/TaskComposer";
import { buildSprintDraftFromAskThread, type ComposerDraft } from "./components/composerHandoff";
import { TaskDetail } from "./components/TaskDetail";
import { humanizeDiffSummary } from "./components/humanize";
import {
  canGoBackInApp,
  commitHistory,
  formatDocumentTitle,
  HOME_ROUTE,
  readCurrentRoute,
  syncInitialHistory,
  type RouteState,
} from "./router";
import type {
  AskLiveStatus,
  AskPhase,
  AskThread,
  AskTool,
  BootstrapData,
  Project,
  ProviderQuotas,
  Question,
  SwarmEvent,
  Task,
  ToolEvent,
} from "./types";

const RECENT_PUBLISHED_MAX_HOURS = 48;
const RECENT_PUBLISHED_LIMIT = 6;

function taskTimestampMs(t: Task): number {
  const raw = t.finished_at || t.updated_at || t.created_at || "";
  const ts = Date.parse(raw);
  return Number.isNaN(ts) ? 0 : ts;
}

function formatReleaseElapsed(startedAt?: string, nowMs: number = Date.now()): string {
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

export default function App() {
  const [data, setData] = useState<BootstrapData | null>(null);
  const [connected, setConnected] = useState(false);
  const initialUiVersionRef = useRef<string | null>(null);
  const [updateAvailable, setUpdateAvailable] = useState(false);
  const [route, setRoute] = useState<RouteState>(() => readCurrentRoute());
  const { nav, selectedProjectId, selectedTaskId } = route;
  const [loadedTaskMeta, setLoadedTaskMeta] = useState<{ id: string; title: string } | null>(null);
  const [statusFilter, setStatusFilter] = useState<string>("all");
  const [search, setSearch] = useState("");
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [collapsedMissions, setCollapsedMissions] = useState<Record<string, boolean>>({});
  const [showArchivedOlder, setShowArchivedOlder] = useState(false);
  const [archivingId, setArchivingId] = useState<string>("");
  const [archivingOlder, setArchivingOlder] = useState(false);

  const [showNewProject, setShowNewProject] = useState(false);
  const [editingProject, setEditingProject] = useState<Project | null>(null);
  const [showPalette, setShowPalette] = useState(false);
  const [releasingId, setReleasingId] = useState<string>("");
  const [releaseClockMs, setReleaseClockMs] = useState<number>(() => Date.now());
  const [quotas, setQuotas] = useState<ProviderQuotas | null>(null);

  // Live streaming buffers keyed by taskId
  const [liveTextByTask, setLiveTextByTask] = useState<Record<string, string>>({});
  const [liveToolsByTask, setLiveToolsByTask] = useState<Record<string, ToolEvent[]>>({});
  const [lastToolByTask, setLastToolByTask] = useState<Record<string, ToolEvent>>({});
  const [refreshTick, setRefreshTick] = useState(0);

  // Quick Ask drawer state (strictly separate from Activity tasks)
  const [askOpen, setAskOpen] = useState(false);
  const [askProjectId, setAskProjectId] = useState<string>("");
  const [activeAsk, setActiveAsk] = useState<AskThread | null>(null);
  const [askHistory, setAskHistory] = useState<AskThread[]>([]);
  const [askLiveTextById, setAskLiveTextById] = useState<Record<string, string>>({});
  const [askLiveToolsById, setAskLiveToolsById] = useState<Record<string, AskTool[]>>({});
  const [askLiveStatusById, setAskLiveStatusById] = useState<Record<string, AskLiveStatus>>({});
  const [composerDraft, setComposerDraft] = useState<ComposerDraft | null>(null);
  const draftNonceRef = useRef(0);
  const consumeComposerDraftInApp = useCallback((nonce: number) => {
    setComposerDraft((cur) => (cur?.nonce === nonce ? null : cur));
  }, []);

  // Inline quick-answer state for open questions
  const [inlineAnswers, setInlineAnswers] = useState<Record<string, string>>({});

  const navigate = useCallback((next: RouteState, opts?: { replace?: boolean }) => {
    commitHistory(next, opts);
    setRoute(next);
  }, []);

  // Initialize browser history state and handle Back/Forward (popstate)
  useEffect(() => {
    syncInitialHistory(readCurrentRoute());
    const onPopState = () => {
      const next = readCurrentRoute();
      syncInitialHistory(next);
      setRoute(next);
      setSidebarOpen(false);
    };
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, []);

  // Gracefully fall back if a deep-linked project ID does not exist
  useEffect(() => {
    if (!data) return;
    if (selectedProjectId && !data.projects.some((p) => p.id === selectedProjectId)) {
      if (selectedTaskId) {
        navigate(
          { nav: "all", selectedProjectId: null, selectedTaskId },
          { replace: true }
        );
      } else {
        navigate(HOME_ROUTE, { replace: true });
      }
    }
  }, [data, selectedProjectId, selectedTaskId, navigate]);

  const handleTaskNotFound = useCallback(() => {
    navigate(HOME_ROUTE, { replace: true });
  }, [navigate]);

  const handleTaskLoaded = useCallback((task: Task) => {
    setLoadedTaskMeta((prev) =>
      prev && prev.id === task.id && prev.title === task.title
        ? prev
        : { id: task.id, title: task.title }
    );
  }, []);

  const checkUiVersion = useCallback((nextVersion?: string | null) => {
    const v = (nextVersion || "").trim();
    if (!v) return;
    if (initialUiVersionRef.current === null) {
      initialUiVersionRef.current = v;
      return;
    }
    if (v !== initialUiVersionRef.current) {
      setUpdateAvailable(true);
    }
  }, []);

  const refresh = useCallback(async () => {
    try {
      const boot = await api.bootstrap();
      checkUiVersion(boot.ui_version);
      setData(boot);
      setRefreshTick((t) => t + 1);
    } catch {
      // keep existing state on transient hiccup
    }
  }, [checkUiVersion]);

  useEffect(() => {
    refresh();
    api.quotas().then(setQuotas).catch(() => {});
    const qTimer = setInterval(() => {
      api.quotas().then(setQuotas).catch(() => {});
    }, 90_000);
    return () => clearInterval(qTimer);
  }, [refresh]);

  useEffect(() => {
    const hasActiveRelease = Boolean(
      data?.projects.some((p) =>
        p.release_status === "watching_ci" ||
        p.release_status === "releasing" ||
        p.release_status === "healing"
      )
    );
    if (!hasActiveRelease) return;
    setReleaseClockMs(Date.now());
    const timer = setInterval(() => setReleaseClockMs(Date.now()), 30_000);
    return () => clearInterval(timer);
  }, [data?.projects]);

  // Global ⌘K shortcut
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setShowPalette((v) => !v);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const refreshAskHistory = useCallback(async (projectId?: string) => {
    try {
      const res = await api.listAsks(projectId || undefined, 50);
      setAskHistory(res.asks);
    } catch {
      // ignore transient errors
    }
  }, []);

  // Live SSE subscription
  useEffect(() => {
    const es = new EventSource("/api/events");
    let hasOpenedOnce = false;
    es.onopen = () => {
      setConnected(true);
      if (hasOpenedOnce) {
        refresh();
      }
      hasOpenedOnce = true;
    };
    es.onerror = () => setConnected(false);

    const handleEvent = (raw: MessageEvent) => {
      try {
        const ev = JSON.parse(raw.data) as SwarmEvent;
        if (ev.kind === "server.hello") {
          checkUiVersion(String(ev.payload.ui_version || ""));
          return;
        }
        if (ev.kind === "ask.status") {
          const tid = String(ev.payload.thread_id || "");
          const phase = String(ev.payload.phase || "searching") as AskPhase;
          const startedAt = String(ev.payload.started_at || "");
          if (tid) {
            setAskLiveStatusById((prev) => ({
              ...prev,
              [tid]: {
                phase,
                started_at: startedAt || prev[tid]?.started_at || new Date().toISOString(),
              },
            }));
          }
          return;
        }
        if (ev.kind === "ask.delta") {
          const tid = String(ev.payload.thread_id || "");
          const delta = String(ev.payload.delta || "");
          const startedAt = String(ev.payload.started_at || "");
          if (tid && delta) {
            setAskLiveTextById((prev) => ({ ...prev, [tid]: (prev[tid] || "") + delta }));
            setAskLiveStatusById((prev) => ({
              ...prev,
              [tid]: {
                phase: "answering",
                started_at: prev[tid]?.started_at || startedAt || new Date().toISOString(),
              },
            }));
          }
          return;
        }
        if (ev.kind === "ask.tool") {
          const tid = String(ev.payload.thread_id || "");
          if (tid) {
            const tool = ev.payload as unknown as AskTool;
            if (tool.phase || tool.started_at) {
              setAskLiveStatusById((prev) => ({
                ...prev,
                [tid]: {
                  phase: (tool.phase || prev[tid]?.phase || "searching") as AskPhase,
                  started_at: prev[tid]?.started_at || tool.started_at || new Date().toISOString(),
                },
              }));
            }
            setAskLiveToolsById((prev) => {
              const cur = [...(prev[tid] || [])];
              const incomingSig = `${tool.name}:${JSON.stringify(tool.parameters || {})}`;
              if (tool.state === "DONE") {
                for (let i = cur.length - 1; i >= 0; i -= 1) {
                  const sig = `${cur[i].name}:${JSON.stringify(cur[i].parameters || {})}`;
                  if (cur[i].state !== "DONE" && (sig === incomingSig || cur[i].name === tool.name)) {
                    cur[i] = { ...cur[i], ...tool, state: "DONE" };
                    return { ...prev, [tid]: cur.slice(-16) };
                  }
                }
              } else {
                const last = cur[cur.length - 1];
                if (
                  last &&
                  last.state !== "DONE" &&
                  `${last.name}:${JSON.stringify(last.parameters || {})}` === incomingSig
                ) {
                  return prev;
                }
              }
              return { ...prev, [tid]: [...cur, tool].slice(-16) };
            });
          }
          return;
        }
        if (ev.kind === "ask.done") {
          const tid = String(ev.payload.thread_id || "");
          const updatedThread = ev.payload.thread as AskThread | undefined;
          if (tid) {
            setAskLiveTextById((prev) => {
              const next = { ...prev };
              delete next[tid];
              return next;
            });
            setAskLiveToolsById((prev) => {
              const next = { ...prev };
              delete next[tid];
              return next;
            });
            setAskLiveStatusById((prev) => {
              const next = { ...prev };
              delete next[tid];
              return next;
            });
            if (updatedThread) {
              setActiveAsk((prev) => (prev && prev.id === tid ? updatedThread : prev));
            } else {
              api
                .getAsk(tid)
                .then((r) => setActiveAsk((prev) => (prev && prev.id === tid ? r.ask : prev)))
                .catch(() => {});
            }
          }
          refreshAskHistory();
          return;
        }
        if (ev.kind === "ask.deleted") {
          const tid = String(ev.payload.thread_id || "");
          if (tid) {
            setAskHistory((prev) => prev.filter((a) => a.id !== tid));
            setActiveAsk((prev) => (prev && prev.id === tid ? null : prev));
          }
          return;
        }
        if (ev.kind === "stream.delta") {
          const delta = String(ev.payload.delta || "");
          if (delta && ev.task_id) {
            setLiveTextByTask((prev) => ({ ...prev, [ev.task_id]: (prev[ev.task_id] || "") + delta }));
          }
          return;
        }
        if (ev.kind === "stream.tool") {
          const tool = ev.payload as unknown as ToolEvent;
          if (ev.task_id) {
            setLastToolByTask((prev) => ({ ...prev, [ev.task_id]: tool }));
            setLiveToolsByTask((prev) => {
              const cur = prev[ev.task_id] || [];
              if (tool.state === "DONE") {
                return { ...prev, [ev.task_id]: cur.filter((t) => t.state !== "ACTIVE") };
              }
              return { ...prev, [ev.task_id]: [...cur.slice(-15), tool] };
            });
            if (tool.state === "DONE") {
              setRefreshTick((t) => t + 1);
            }
          }
          return;
        }
        if (ev.kind === "message.created" || ev.kind === "task.updated") {
          if (ev.task_id && ev.kind === "message.created") {
            setLiveTextByTask((prev) => {
              const next = { ...prev };
              delete next[ev.task_id];
              return next;
            });
          }
          refresh();
          return;
        }
        refresh();
      } catch {
        // ignore parse issues
      }
    };

    const kinds = [
      "server.hello",
      "ask.status",
      "ask.delta",
      "ask.tool",
      "ask.done",
      "ask.deleted",
      "stream.delta",
      "stream.tool",
      "stream.subagent",
      "task.created",
      "task.updated",
      "task.deleted",
      "message.created",
      "questions.created",
      "question.answered",
      "project.created",
      "project.updated",
      "project.deleted",
      "settings.updated",
    ];
    for (const k of kinds) {
      es.addEventListener(k, handleEvent as EventListener);
    }

    return () => es.close();
  }, [refresh, refreshAskHistory, checkUiVersion]);

  const tasks = data?.tasks || [];

  const { taskById, childrenByParent } = useMemo(() => {
    const byId = new Map<string, Task>();
    const byParent = new Map<string, Task[]>();
    for (const t of tasks) {
      byId.set(t.id, t);
    }
    for (const t of tasks) {
      if (t.parent_task_id) {
        const list = byParent.get(t.parent_task_id) || [];
        list.push(t);
        byParent.set(t.parent_task_id, list);
      }
    }
    return { taskById: byId, childrenByParent: byParent };
  }, [tasks]);

  const activeProjectForTitle = selectedProjectId
    ? data?.projects.find((p) => p.id === selectedProjectId) || null
    : null;
  const activeTaskTitle = selectedTaskId
    ? taskById.get(selectedTaskId)?.title ||
      (loadedTaskMeta?.id === selectedTaskId ? loadedTaskMeta.title : null)
    : null;

  useEffect(() => {
    document.title = formatDocumentTitle(route, {
      taskTitle: activeTaskTitle,
      projectName: activeProjectForTitle?.name || null,
    });
  }, [route, activeTaskTitle, activeProjectForTitle?.name]);

  if (!data) {
    return (
      <div className="h-full flex items-center justify-center bg-[#09090b] text-zinc-400 text-sm">
        <Loader2 className="w-4 h-4 animate-spin mr-2 text-amber-400" /> Connecting to Swarm...
      </div>
    );
  }

  const projects = data.projects;
  const openQuestions = data.open_questions;
  const needsYouTasks = tasks.filter((t) => NEEDS_YOU_STATUSES.includes(t.status) && !t.archived);
  const activeProject = selectedProjectId ? projects.find((p) => p.id === selectedProjectId) || null : null;

  // Global active swarming agents count (workers + standalone + missions still decomposing)
  const globalSwarmingCount = tasks.filter(
    (t) =>
      !t.archived &&
      (LIVE_AGENT_STATUSES.includes(t.status) ||
        (t.status === "swarming" && (childrenByParent.get(t.id)?.length || 0) === 0))
  ).length;

  // Current scope tasks (for All or specific Project view)
  const viewTasks = tasks.filter((t) => {
    if (nav === "project" && selectedProjectId && t.project_id !== selectedProjectId) return false;
    return true;
  });

  // Live Swarm Deck items for current view (All or Project)
  const deckAgents =
    nav === "needs_you"
      ? []
      : viewTasks.filter(
          (t) =>
            !t.archived &&
            (LIVE_AGENT_STATUSES.includes(t.status) ||
              (t.status === "swarming" && (childrenByParent.get(t.id)?.length || 0) === 0))
        );

  const deckMissions =
    nav === "needs_you"
      ? []
      : viewTasks
          .filter((t) => !t.parent_task_id && !t.archived)
          .map((mission) => ({ mission, workers: childrenByParent.get(mission.id) || [] }))
          .filter(
            ({ mission, workers }) =>
              workers.length > 0 &&
              (mission.status === "swarming" || workers.some((w) => LIVE_AGENT_STATUSES.includes(w.status)))
          );

  // Track IDs already shown in the top In Progress panel so the default All list never duplicates them
  const deckDisplayedIds = new Set<string>();
  for (const a of deckAgents) deckDisplayedIds.add(a.id);
  for (const { mission, workers } of deckMissions) {
    if (!workers.some((w) => NEEDS_YOU_STATUSES.includes(w.status))) {
      deckDisplayedIds.add(mission.id);
    }
  }

  // Top-level tasks in the current view scope
  const viewTopLevel = viewTasks.filter((t) => !(t.parent_task_id && taskById.has(t.parent_task_id)));

  // Recently Published = non-archived shipped sprints within last 48h, capped to the 6 most recent
  const recentCutoffMs = Date.now() - RECENT_PUBLISHED_MAX_HOURS * 3_600_000;
  const unarchivedPublished = viewTopLevel
    .filter((t) => t.status === "shipped" && !t.archived)
    .sort((a, b) => taskTimestampMs(b) - taskTimestampMs(a));
  const recentPublishedIds = new Set(
    unarchivedPublished
      .filter((t) => taskTimestampMs(t) >= recentCutoffMs)
      .slice(0, RECENT_PUBLISHED_LIMIT)
      .map((t) => t.id)
  );
  const unarchivedOlderPublished = unarchivedPublished.filter((t) => !recentPublishedIds.has(t.id));
  const archivedCountInView = viewTopLevel.filter((t) => Boolean(t.archived)).length;

  const isDefaultAllView = nav !== "needs_you" && statusFilter === "all" && !search.trim();

  const matchesTaskFilter = (t: Task): boolean => {
    const isArch = Boolean(t.archived);
    if (nav === "needs_you" && (!NEEDS_YOU_STATUSES.includes(t.status) || isArch)) return false;
    if (nav === "project" && selectedProjectId && t.project_id !== selectedProjectId) return false;
    if (statusFilter === "archived") {
      if (!isArch) return false;
    } else if (statusFilter !== "all") {
      if (isArch) return false;
      if (statusFilter === "active" && !ACTIVE_STATUSES.includes(t.status)) return false;
      if (statusFilter === "needs_you" && !NEEDS_YOU_STATUSES.includes(t.status)) return false;
      if (statusFilter === "ready" && t.status !== "ready") return false;
      if (statusFilter === "shipped" && t.status !== "shipped") return false;
      if (statusFilter === "failed" && t.status !== "failed" && t.status !== "stopped") return false;
    }
    if (search.trim()) {
      const s = search.toLowerCase();
      if (!t.title.toLowerCase().includes(s) && !(t.project_name || "").toLowerCase().includes(s)) return false;
    }
    return true;
  };

  // Build grouped list: top-level tasks/missions (with nested child workers) + any orphan child tasks
  interface TaskRowGroup {
    task: Task;
    children: Task[];
    allChildren: Task[];
  }

  const groupedRows: TaskRowGroup[] = [];
  const priorityRows: TaskRowGroup[] = [];
  const recentPublishedRows: TaskRowGroup[] = [];
  const archivedAndOlderRows: TaskRowGroup[] = [];

  if (isDefaultAllView) {
    for (const t of viewTopLevel) {
      const allKids = childrenByParent.get(t.id) || [];
      const row: TaskRowGroup = { task: t, children: allKids, allChildren: allKids };
      if (t.archived) {
        archivedAndOlderRows.push(row);
        continue;
      }
      if (deckDisplayedIds.has(t.id)) {
        // Already shown in the compact top In Progress panel — never duplicate on default All view
        continue;
      }
      if (t.status === "shipped") {
        if (recentPublishedIds.has(t.id)) {
          recentPublishedRows.push(row);
        } else {
          archivedAndOlderRows.push(row);
        }
        continue;
      }
      priorityRows.push(row);
    }
    recentPublishedRows.sort((a, b) => taskTimestampMs(b.task) - taskTimestampMs(a.task));
    archivedAndOlderRows.sort((a, b) => taskTimestampMs(b.task) - taskTimestampMs(a.task));
    groupedRows.push(...priorityRows, ...recentPublishedRows);
  } else {
    for (const t of tasks) {
      if (t.parent_task_id && taskById.has(t.parent_task_id)) {
        // Rendered nested underneath its parent mission
        continue;
      }
      const allKids = childrenByParent.get(t.id) || [];
      const matchingKids = allKids.filter(matchesTaskFilter);
      const parentMatches = matchesTaskFilter(t);
      if (!parentMatches && matchingKids.length === 0) continue;

      // If a narrow filter or search matched specific kids, show those; otherwise show all kids
      const narrowFilter = nav === "needs_you" || statusFilter !== "all" || Boolean(search.trim());
      const shownKids = narrowFilter && !parentMatches ? matchingKids : allKids;
      groupedRows.push({ task: t, children: shownKids, allChildren: allKids });
    }
  }

  const showArchiveOlderAction =
    nav !== "needs_you" &&
    statusFilter !== "archived" &&
    (unarchivedOlderPublished.length > 0 ||
      unarchivedPublished.length >= 3 ||
      (statusFilter === "shipped" && unarchivedPublished.length > 0));

  const agyBackend = data.backends.find((b) => b.id === "agy");
  const showAgyAuthBanner =
    data.settings.default_backend === "agy" && agyBackend && agyBackend.installed && !agyBackend.authenticated;

  async function quickAnswer(q: Question, ans: string) {
    if (!ans.trim()) return;
    await api.answerQuestions(q.task_id, { [q.id]: ans.trim() });
    setInlineAnswers((p) => {
      const n = { ...p };
      delete n[q.id];
      return n;
    });
    refresh();
  }

  async function stopAgent(taskId: string) {
    await api.stopTask(taskId);
    refresh();
  }

  async function toggleArchive(t: Task) {
    setArchivingId(t.id);
    try {
      await api.archiveTask(t.id, !Boolean(t.archived));
      await refresh();
    } finally {
      setArchivingId("");
    }
  }

  async function archiveOlderPublished() {
    setArchivingOlder(true);
    try {
      const projectOpt = activeProject ? { project_id: activeProject.id } : {};
      if (unarchivedOlderPublished.length > 0) {
        await api.archiveCompleted({
          ...projectOpt,
          older_than_hours: RECENT_PUBLISHED_MAX_HOURS,
          keep_recent: RECENT_PUBLISHED_LIMIT,
        });
      } else {
        await api.archiveCompleted(projectOpt);
      }
      await refresh();
    } finally {
      setArchivingOlder(false);
    }
  }

  function renderTaskRowGroup({ task: t, children, allChildren }: TaskRowGroup, opts?: { muted?: boolean }) {
    const isMission = allChildren.length > 0;
    const isCollapsed = Boolean(collapsedMissions[t.id]);
    const readyKids = allChildren.filter((w) => w.status === "ready" || w.status === "shipped").length;
    const activeKids = allChildren.filter((w) => ACTIVE_STATUSES.includes(w.status)).length;
    const donePct = isMission ? Math.round((readyKids / allChildren.length) * 100) : 0;
    const activePct = isMission ? Math.round((activeKids / allChildren.length) * 100) : 0;
    const isArchived = Boolean(t.archived);
    const canArchiveToggle = t.status === "shipped" || isArchived;
    const isBusyArchive = archivingId === t.id;

    return (
      <div key={t.id} className={isMission ? "bg-[#111116]/60" : ""}>
        <div
          className={`flex items-center justify-between gap-3 px-4 py-3 hover:bg-zinc-900/70 transition group ${
            opts?.muted ? "opacity-80 hover:opacity-100" : ""
          }`}
        >
          <div className="flex items-center gap-2.5 min-w-0 flex-1">
            {isMission ? (
              <button
                onClick={(e) => {
                  e.stopPropagation();
                  toggleMissionCollapse(t.id);
                }}
                className="rounded p-0.5 text-zinc-500 hover:text-zinc-200 hover:bg-zinc-800 shrink-0"
                title={isCollapsed ? "Expand parallel tracks" : "Collapse parallel tracks"}
              >
                {isCollapsed ? (
                  <ChevronRight className="w-3.5 h-3.5" />
                ) : (
                  <ChevronDown className="w-3.5 h-3.5" />
                )}
              </button>
            ) : (
              <StatusDot status={t.status} />
            )}

            <button
              onClick={() => openTask(t.id)}
              className="min-w-0 flex-1 text-left"
            >
              <div className="flex items-center gap-2 flex-wrap">
                {isMission && (
                  <span className="inline-flex items-center rounded border border-zinc-700/80 bg-zinc-900 px-1.5 py-0.5 text-[10px] font-medium text-zinc-300 shrink-0">
                    Parallel
                  </span>
                )}
                <span className="text-sm font-medium text-zinc-100 truncate group-hover:text-white">
                  {t.title}
                </span>
                {!activeProject && (
                  <span className="rounded bg-zinc-800/90 px-1.5 py-0.5 text-[10px] text-zinc-400 shrink-0">
                    {t.project_name}
                  </span>
                )}
                {isArchived && (
                  <span className="rounded border border-zinc-800 bg-zinc-950 px-1.5 py-0.5 text-[10px] text-zinc-500 shrink-0">
                    Archived
                  </span>
                )}
              </div>

              <div className="flex items-center gap-2.5 mt-0.5 text-[11px] text-zinc-500 flex-wrap">
                {isMission ? (
                  <>
                    <span className="font-mono text-zinc-400 tabular-nums">
                      <span className="text-zinc-200">{readyKids}</span>/{allChildren.length} complete
                    </span>
                    <div className="w-20 h-1 rounded-full bg-zinc-800 overflow-hidden flex">
                      {donePct > 0 && (
                        <div
                          className="h-full bg-emerald-400/90 transition-all duration-500"
                          style={{ width: `${donePct}%` }}
                        />
                      )}
                      {activePct > 0 && (
                        <div
                          className="h-full bg-zinc-400/50 transition-all duration-500"
                          style={{ width: `${Math.min(100 - donePct, activePct)}%` }}
                        />
                      )}
                    </div>
                  </>
                ) : null}
                {t.diff_summary && !isMission && (
                  <span className="text-zinc-400">{humanizeDiffSummary(t.diff_summary)}</span>
                )}
                {t.error && (
                  <span className="text-rose-400 truncate max-w-[260px]">{t.error}</span>
                )}
                <span>{timeAgo(t.finished_at || t.updated_at)}</span>
              </div>
            </button>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            {canArchiveToggle && (
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  toggleArchive(t);
                }}
                disabled={isBusyArchive}
                className={`inline-flex items-center justify-center rounded-md border border-zinc-800 bg-zinc-950/80 p-1.5 text-zinc-400 hover:text-zinc-100 hover:border-zinc-700 disabled:opacity-50 transition ${
                  isBusyArchive
                    ? "opacity-100"
                    : "opacity-0 group-hover:opacity-100 focus:opacity-100"
                }`}
                title={isArchived ? "Restore to activity" : "Archive"}
                aria-label={isArchived ? `Restore ${t.title}` : `Archive ${t.title}`}
              >
                {isBusyArchive ? (
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                ) : isArchived ? (
                  <ArchiveRestore className="w-3.5 h-3.5" />
                ) : (
                  <Archive className="w-3.5 h-3.5" />
                )}
              </button>
            )}
            <button
              onClick={() => openTask(t.id)}
              className="flex items-center gap-2 shrink-0"
            >
              <StatusBadge status={t.status} compact />
              <ChevronRight className="w-4 h-4 text-zinc-600 group-hover:text-zinc-400" />
            </button>
          </div>
        </div>

        {/* Nested Parallel Tracks */}
        {isMission && !isCollapsed && children.length > 0 && (
          <div className="pl-6 pr-3 pb-2.5 space-y-1">
            <div className="border-l border-zinc-800 pl-3 space-y-1">
              {children.map((w) => (
                <button
                  key={w.id}
                  onClick={() => openTask(w.id)}
                  className="w-full flex items-center justify-between gap-3 rounded-lg px-3 py-2 text-left bg-zinc-950/60 hover:bg-zinc-900/90 border border-zinc-800/60 hover:border-zinc-700 transition group"
                >
                  <div className="flex items-center gap-2.5 min-w-0">
                    <StatusDot status={w.status} />
                    <div className="min-w-0">
                      <div className="text-xs font-medium text-zinc-200 truncate group-hover:text-white">
                        {w.title}
                      </div>
                      <div className="flex items-center gap-2 mt-0.5 text-[10px] text-zinc-500">
                        {w.diff_summary && (
                          <span className="text-zinc-400">{humanizeDiffSummary(w.diff_summary)}</span>
                        )}
                        {w.error && (
                          <span className="text-rose-400 truncate max-w-[220px]">{w.error}</span>
                        )}
                        <span>{timeAgo(w.updated_at)}</span>
                      </div>
                    </div>
                  </div>
                  <div className="flex items-center gap-1.5 shrink-0">
                    <StatusBadge status={w.status} compact />
                    <ChevronRight className="w-3.5 h-3.5 text-zinc-600 group-hover:text-zinc-400" />
                  </div>
                </button>
              ))}
            </div>
          </div>
        )}
      </div>
    );
  }

  function openProject(pid: string) {
    navigate({ nav: "project", selectedProjectId: pid, selectedTaskId: null });
    setSidebarOpen(false);
  }

  function openTask(tid: string, explicitProjectId?: string | null) {
    let projectContext: string | null = null;
    if (explicitProjectId !== undefined) {
      projectContext = explicitProjectId;
    } else if (nav === "project" && selectedProjectId) {
      const knownTask = taskById.get(tid);
      if (!knownTask || knownTask.project_id === selectedProjectId) {
        projectContext = selectedProjectId;
      }
    }
    const nextNav = projectContext ? "project" : nav === "project" ? "all" : nav;
    navigate({
      nav: nextNav,
      selectedProjectId: projectContext,
      selectedTaskId: tid,
    });
    setSidebarOpen(false);
  }

  function goBackFromTask() {
    if (canGoBackInApp()) {
      window.history.back();
      return;
    }
    if (selectedProjectId) {
      navigate({ nav: "project", selectedProjectId, selectedTaskId: null });
    } else if (nav === "needs_you" || nav === "insights" || nav === "settings") {
      navigate({ nav, selectedProjectId: null, selectedTaskId: null });
    } else {
      navigate(HOME_ROUTE);
    }
  }

  function toggleMissionCollapse(missionId: string) {
    setCollapsedMissions((prev) => ({ ...prev, [missionId]: !prev[missionId] }));
  }

  async function submitQuickAsk(
    question: string,
    projectId: string,
    threadId?: string,
    opts?: { backend?: string; model?: string }
  ) {
    const res = await api.ask({
      project_id: threadId ? undefined : projectId,
      thread_id: threadId,
      question,
      backend: opts?.backend,
      model: opts?.model,
    });
    setAskProjectId(res.ask.project_id);
    setActiveAsk(res.ask);
    setAskLiveTextById((prev) => ({ ...prev, [res.ask.id]: "" }));
    setAskLiveToolsById((prev) => ({ ...prev, [res.ask.id]: [] }));
    setAskLiveStatusById((prev) => ({
      ...prev,
      [res.ask.id]: { phase: "searching", started_at: new Date().toISOString() },
    }));
    refreshAskHistory();
  }

  async function openQuickAsk(opts: {
    projectId?: string;
    question?: string;
    backend?: string;
    model?: string;
  }) {
    const pid = opts.projectId || activeProject?.id || askProjectId || projects[0]?.id || "";
    setAskProjectId(pid);
    setAskOpen(true);
    refreshAskHistory();
    if (opts.question && pid) {
      await submitQuickAsk(opts.question, pid, undefined, {
        backend: opts.backend,
        model: opts.model,
      });
    } else if (activeAsk && activeAsk.project_id !== pid) {
      setActiveAsk(null);
    }
  }

  async function selectAskThread(threadId: string) {
    try {
      const res = await api.getAsk(threadId);
      setActiveAsk(res.ask);
      setAskProjectId(res.ask.project_id);
    } catch {
      // ignore
    }
  }

  async function stopAskThread(threadId: string) {
    await api.stopAsk(threadId);
    const res = await api.getAsk(threadId).catch(() => null);
    if (res) setActiveAsk(res.ask);
  }

  async function deleteAskThread(threadId: string) {
    await api.deleteAsk(threadId);
    setAskHistory((prev) => prev.filter((a) => a.id !== threadId));
    setActiveAsk((prev) => (prev && prev.id === threadId ? null : prev));
  }

  function turnAskIntoSprint(thread: AskThread) {
    const nextNonce = Math.max(Date.now(), draftNonceRef.current + 1);
    draftNonceRef.current = nextNonce;
    const draft = buildSprintDraftFromAskThread(thread, nextNonce);

    setAskOpen(false);
    const hasThreadProject = projects.some((p) => p.id === thread.project_id);
    if (nav === "all" || !hasThreadProject) {
      navigate(HOME_ROUTE);
    } else {
      navigate({ nav: "project", selectedProjectId: thread.project_id, selectedTaskId: null });
    }
    setComposerDraft(draft);
  }

  const sidebarContent = (
    <div className="flex flex-col h-full bg-[#0c0c0f] border-r border-zinc-800/90 w-64 shrink-0">
      {/* Brand */}
      <div className="px-4 py-3.5 border-b border-zinc-800/80">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <SwarmLogo size={26} />
            <div>
              <div className="text-[14px] font-semibold tracking-[-0.02em] text-zinc-100 leading-none">
                Swarm
              </div>
              <div className="text-[10px] text-zinc-500 mt-1 font-mono">{data.host.hostname}</div>
            </div>
          </div>
          <button
            onClick={() => setShowPalette(true)}
            className="inline-flex items-center gap-0.5 rounded-md border border-zinc-800 bg-zinc-900/80 px-1.5 py-0.5 text-[10px] text-zinc-500 hover:text-zinc-200 font-mono transition"
            title="Command Palette (⌘K)"
          >
            <Command className="w-2.5 h-2.5" />K
          </button>
        </div>
      </div>

      {/* Primary nav */}
      <div className="p-2 space-y-0.5">
        <button
          onClick={() => {
            navigate({ nav: "needs_you", selectedProjectId: null, selectedTaskId: null });
            setSidebarOpen(false);
          }}
          className={`w-full flex items-center justify-between rounded-lg px-2.5 py-2 text-xs font-medium transition ${
            nav === "needs_you" && !selectedTaskId
              ? "bg-zinc-800/90 text-zinc-100"
              : "text-zinc-400 hover:text-zinc-200 hover:bg-zinc-900"
          }`}
        >
          <span className="inline-flex items-center gap-2">
            <Bell className={`w-3.5 h-3.5 ${needsYouTasks.length > 0 ? "text-amber-400" : ""}`} />
            Needs You
          </span>
          {needsYouTasks.length > 0 && (
            <span className="rounded-full bg-amber-500/20 border border-amber-500/40 px-1.5 py-0.2 text-[10px] font-semibold text-amber-300">
              {needsYouTasks.length}
            </span>
          )}
        </button>

        <button
          onClick={() => {
            navigate(HOME_ROUTE);
            setSidebarOpen(false);
          }}
          className={`w-full flex items-center justify-between rounded-lg px-2.5 py-2 text-xs font-medium transition ${
            nav === "all" && !selectedTaskId
              ? "bg-zinc-800/90 text-zinc-100"
              : "text-zinc-400 hover:text-zinc-200 hover:bg-zinc-900"
          }`}
        >
          <span className="inline-flex items-center gap-2">
            <Layers className="w-3.5 h-3.5" />
            Activity
          </span>
          <span className="text-[11px] text-zinc-500 font-mono tabular-nums">
            {globalSwarmingCount > 0 ? `${globalSwarmingCount} live` : tasks.length}
          </span>
        </button>

        <button
          onClick={() => {
            navigate({ nav: "insights", selectedProjectId: null, selectedTaskId: null });
            setSidebarOpen(false);
          }}
          className={`w-full flex items-center justify-between rounded-lg px-2.5 py-2 text-xs font-medium transition ${
            nav === "insights" && !selectedTaskId
              ? "bg-zinc-800/90 text-zinc-100"
              : "text-zinc-400 hover:text-zinc-200 hover:bg-zinc-900"
          }`}
        >
          <span className="inline-flex items-center gap-2">
            <BarChart3 className="w-3.5 h-3.5" />
            Usage & Insights
          </span>
        </button>
      </div>

      {/* Projects */}
      <div className="flex-1 overflow-y-auto px-2 pt-2">
        <div className="flex items-center justify-between px-2.5 mb-1.5">
          <span className="text-[10px] font-semibold uppercase tracking-wider text-zinc-500">
            Projects ({projects.length})
          </span>
          <button
            onClick={() => setShowNewProject(true)}
            className="rounded p-0.5 text-zinc-500 hover:text-emerald-400 hover:bg-zinc-800"
            title="Onboard or bootstrap project"
          >
            <Plus className="w-3.5 h-3.5" />
          </button>
        </div>

        <div className="space-y-0.5">
          {projects.map((p) => {
            const active = nav === "project" && selectedProjectId === p.id && !selectedTaskId;
            return (
              <button
                key={p.id}
                onClick={() => openProject(p.id)}
                className={`w-full flex items-center justify-between rounded-lg px-2.5 py-2 text-xs transition group ${
                  active
                    ? "bg-zinc-800/90 text-zinc-100 font-medium"
                    : "text-zinc-400 hover:text-zinc-200 hover:bg-zinc-900"
                }`}
              >
                <span className="inline-flex items-center gap-2 min-w-0">
                  <FolderGit2 className="w-3.5 h-3.5 text-zinc-500 shrink-0" />
                  <span className="truncate">{p.name}</span>
                </span>
                <span className="inline-flex items-center gap-1.5 shrink-0">
                  {(p.needs_you_count || 0) > 0 && (
                    <span className="w-2 h-2 rounded-full bg-amber-400" title="Needs your input" />
                  )}
                  {(p.active_count || 0) > 0 && (
                    <span
                      className="inline-flex items-center gap-1 text-[10px] font-mono text-zinc-300 tabular-nums"
                      title="Running"
                    >
                      <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse" />
                      {p.active_count}
                    </span>
                  )}
                  {(p.ready_count || 0) > 0 && (
                    <span className="text-[10px] font-mono text-emerald-400">{p.ready_count}</span>
                  )}
                </span>
              </button>
            );
          })}
        </div>

        <button
          onClick={() => setShowNewProject(true)}
          className="mt-2 w-full flex items-center gap-2 rounded-lg border border-dashed border-zinc-800 px-2.5 py-2 text-xs text-zinc-500 hover:text-zinc-200 hover:border-zinc-700 transition"
        >
          <Plus className="w-3.5 h-3.5" /> Onboard / New Project
        </button>
      </div>

      {/* Footer */}
      <div className="border-t border-zinc-800/80 p-2 space-y-1.5">
        {/* Quiet Sidebar Quota Strip (click to open Usage & Insights) */}
        {(() => {
          const gemBuckets = quotas?.agy?.groups?.[0]?.buckets || [];
          const b5h = gemBuckets.find((b) => b.window === "5h");
          const bWk = gemBuckets.find((b) => b.window === "weekly");
          if (!b5h && !bWk) return null;
          const nextReset = formatResetCountdown(b5h?.reset_time || bWk?.reset_time || "");
          return (
            <button
              onClick={() => {
                navigate({ nav: "insights", selectedProjectId: null, selectedTaskId: null });
                setSidebarOpen(false);
              }}
              className="w-full rounded-lg border border-zinc-800/80 bg-[#111114] px-2.5 py-2 text-left hover:border-zinc-700 transition space-y-1.5"
              title="View detailed account quotas & sprint costs"
            >
              <div className="flex items-center justify-between text-[10px]">
                <span className="text-zinc-400 font-medium">Quota remaining</span>
                {nextReset && <span className="text-zinc-500">{nextReset}</span>}
              </div>
              <div className="grid grid-cols-2 gap-2">
                {[b5h, bWk].filter(Boolean).map((b) => {
                  const pct = b!.remaining_pct ?? 0;
                  const bar = pct <= 10 ? "bg-rose-400" : pct <= 25 ? "bg-amber-400" : "bg-emerald-400/85";
                  return (
                    <div key={b!.id} className="space-y-0.5">
                      <div className="flex items-center justify-between text-[10px] tabular-nums">
                        <span className="text-zinc-500">{b!.window === "5h" ? "5h" : "7d"}</span>
                        <span className="font-mono text-zinc-200">{Math.round(pct)}%</span>
                      </div>
                      <div className="h-1 rounded-full bg-zinc-900 overflow-hidden">
                        <div className={`h-full rounded-full ${bar}`} style={{ width: `${Math.max(0, Math.min(100, pct))}%` }} />
                      </div>
                    </div>
                  );
                })}
              </div>
            </button>
          );
        })()}

        <button
          onClick={() => {
            navigate({ nav: "settings", selectedProjectId: null, selectedTaskId: null });
            setSidebarOpen(false);
          }}
          className={`w-full flex items-center justify-between rounded-lg px-2.5 py-2 text-xs font-medium transition ${
            nav === "settings" && !selectedTaskId
              ? "bg-zinc-800/90 text-zinc-100"
              : "text-zinc-400 hover:text-zinc-200 hover:bg-zinc-900"
          }`}
        >
          <span className="inline-flex items-center gap-2">
            <SettingsIcon className="w-3.5 h-3.5" />
            Settings & Backends
          </span>
          <span className="font-mono text-[10px] text-emerald-400">{data.settings.default_backend}</span>
        </button>

        <div className="flex items-center justify-between px-2.5 py-1 text-[10px] text-zinc-500">
          <span className="inline-flex items-center gap-1.5">
            {connected ? (
              <>
                <Wifi className="w-3 h-3 text-emerald-500" /> Live
              </>
            ) : (
              <>
                <WifiOff className="w-3 h-3 text-amber-500" /> Reconnecting
              </>
            )}
          </span>
          <span className="truncate max-w-[120px] font-mono">{data.actor}</span>
        </div>
      </div>
    </div>
  );

  return (
    <div className="flex h-full bg-[#09090b] text-zinc-100 overflow-hidden">
      {/* Desktop sidebar */}
      <div className="hidden md:flex">{sidebarContent}</div>

      {/* Mobile sidebar drawer */}
      {sidebarOpen && (
        <div className="fixed inset-0 z-40 flex md:hidden bg-black/70" onClick={() => setSidebarOpen(false)}>
          <div onClick={(e) => e.stopPropagation()} className="relative h-full">
            {sidebarContent}
            <button
              onClick={() => setSidebarOpen(false)}
              className="absolute top-3 right-3 rounded-lg p-1 text-zinc-400 bg-zinc-900"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>
      )}

      {/* Main Content */}
      <div className="flex-1 flex flex-col min-w-0 h-full overflow-hidden">
        {/* Mobile top bar */}
        <div className="md:hidden flex items-center justify-between border-b border-zinc-800 px-3 py-2.5 bg-[#0c0c0f]">
          <button onClick={() => setSidebarOpen(true)} className="rounded-lg p-1.5 text-zinc-300 hover:bg-zinc-800">
            <Menu className="w-4 h-4" />
          </button>
          <div className="flex items-center gap-2">
            <SwarmLogo size={20} />
            <span className="text-sm font-semibold tracking-[-0.02em]">Swarm</span>
          </div>
          <button onClick={() => setShowPalette(true)} className="rounded-lg p-1.5 text-zinc-400">
            <Search className="w-4 h-4" />
          </button>
        </div>

        {/* Stale-tab update banner when a newer Swarm UI build is live */}
        {updateAvailable && (
          <div
            data-ui-update-banner="true"
            className="border-b border-emerald-500/25 bg-emerald-500/10 px-4 py-2 flex items-center justify-between gap-3 text-xs"
          >
            <span className="inline-flex items-center gap-2 text-emerald-200 font-medium">
              <RefreshCw className="w-3.5 h-3.5 text-emerald-400 shrink-0" />
              Swarm updated — Refresh
            </span>
            <button
              type="button"
              onClick={() => window.location.reload()}
              className="rounded-md bg-emerald-400 px-2.5 py-1 text-[11px] font-semibold text-zinc-950 hover:bg-emerald-300 transition shrink-0"
            >
              Reload
            </button>
          </div>
        )}

        {/* Auth nudge if agy is selected as default but not signed in yet */}
        {showAgyAuthBanner && nav !== "settings" && (
          <div className="border-b border-amber-500/30 bg-amber-500/10 px-4 py-2 flex items-center justify-between gap-3 text-xs">
            <span className="text-amber-200">
              <strong>Antigravity CLI (`agy`)</strong> is installed on {data.host.hostname} — sign in once to start running Swarm agents with Gemini 4 Neon / Carbon.
            </span>
            <button
              onClick={() => {
                navigate({ nav: "settings", selectedProjectId: null, selectedTaskId: null });
              }}
              className="rounded-md bg-amber-400 px-2.5 py-1 text-[11px] font-semibold text-zinc-950 hover:bg-amber-300 shrink-0"
            >
              Sign in now
            </button>
          </div>
        )}

        {selectedTaskId ? (
          <TaskDetail
            taskId={selectedTaskId}
            allTasks={tasks}
            liveText={liveTextByTask[selectedTaskId] || ""}
            liveTools={liveToolsByTask[selectedTaskId] || []}
            refreshTick={refreshTick}
            onBack={goBackFromTask}
            onSelectTask={openTask}
            onDeleted={() => {
              navigate(
                selectedProjectId
                  ? { nav: "project", selectedProjectId, selectedTaskId: null }
                  : HOME_ROUTE,
                { replace: true }
              );
              refresh();
            }}
            onNotFound={handleTaskNotFound}
            onTaskLoaded={handleTaskLoaded}
          />
        ) : nav === "insights" ? (
          <div className="flex-1 overflow-y-auto">
            <InsightsView projects={projects} onSelectTask={openTask} />
          </div>
        ) : nav === "settings" ? (
          <div className="flex-1 overflow-y-auto">
            <SettingsView backends={data.backends} settings={data.settings} host={data.host} onRefresh={refresh} />
          </div>
        ) : (
          <div className="flex-1 overflow-y-auto">
            <div className="max-w-5xl mx-auto px-4 sm:px-6 py-6 space-y-6">
              {/* Page Header */}
              <div className="flex items-start justify-between gap-3 flex-wrap">
                <div>
                  <div className="flex items-center gap-2.5 flex-wrap">
                    <h1 className="text-lg font-semibold tracking-[-0.02em] text-zinc-100">
                      {nav === "needs_you"
                        ? "Needs You"
                        : activeProject
                        ? activeProject.name
                        : "Activity"}
                    </h1>
                    {activeProject && (
                      <>
                        <span className="rounded-md bg-zinc-800 px-2 py-0.5 text-[11px] text-zinc-300">
                          {activeProject.stack}
                        </span>
                        <span className="inline-flex items-center gap-1 text-xs font-mono text-zinc-500">
                          <GitBranch className="w-3 h-3" /> {activeProject.default_branch}
                        </span>
                      </>
                    )}
                  </div>
                  {activeProject ? (
                    <p className="text-xs font-mono text-zinc-500 mt-1">
                      {activeProject.path}
                      {activeProject.verify_cmd ? ` · verify: ${activeProject.verify_cmd}` : ""}
                      {` · ship: ${activeProject.ship_mode}`}
                    </p>
                  ) : null}
                </div>

                {activeProject && (
                  <div className="flex items-center gap-2 flex-wrap">
                    {(() => {
                      const relBranch = (activeProject.release_branch || "").trim();
                      const deployCmd = (activeProject.deploy_cmd || "").trim();
                      const relMode = activeProject.release_mode || "none";
                      const isBranchRelease = Boolean(relBranch) && relBranch !== activeProject.default_branch;
                      const isCommandRelease = !isBranchRelease && Boolean(deployCmd);
                      if ((!isBranchRelease && !isCommandRelease) || relMode === "none") return null;

                      const pending = activeProject.release_pending_count || 0;
                      const rStatus = activeProject.release_status || "";
                      const isRel = releasingId === activeProject.id || rStatus === "releasing";
                      const detail = (activeProject.release_detail || "").trim();
                      const elapsed = formatReleaseElapsed(activeProject.release_started_at, releaseClockMs);

                      if (rStatus === "healing") {
                        const healBase = detail || "Auto-fixing failing checks…";
                        const healLabel = elapsed ? `${healBase} · ${elapsed}` : healBase;
                        const healTitle = activeProject.release_pr_url
                          ? `${activeProject.release_error || healLabel} — Click to open release PR on GitHub`
                          : activeProject.release_error || "Automatically fixing a failing release";
                        const healBody = (
                          <>
                            <Loader2 className="w-3.5 h-3.5 animate-spin text-amber-400 shrink-0" />
                            <span>{healLabel}</span>
                            {activeProject.release_pr_url && (
                              <ExternalLink className="w-3 h-3 text-amber-300/70 shrink-0" />
                            )}
                          </>
                        );
                        return activeProject.release_pr_url ? (
                          <a
                            href={activeProject.release_pr_url}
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

                      if (rStatus === "watching_ci" || isRel) {
                        const activeBase =
                          detail || (isCommandRelease ? "Activating update…" : "Releasing to production…");
                        const activeLabel = elapsed ? `${activeBase} · ${elapsed}` : activeBase;
                        const activeTitle = activeProject.release_pr_url
                          ? `${activeLabel} — Click to open release PR on GitHub`
                          : activeLabel;
                        const relBody = (
                          <>
                            <Loader2 className="w-3.5 h-3.5 animate-spin text-emerald-400 shrink-0" />
                            <span>{activeLabel}</span>
                            {activeProject.release_pr_url && (
                              <ExternalLink className="w-3 h-3 text-zinc-400 shrink-0" />
                            )}
                          </>
                        );
                        return activeProject.release_pr_url ? (
                          <a
                            href={activeProject.release_pr_url}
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
                              activeProject.release_error ||
                              (isCommandRelease
                                ? `Waiting for active sprints to finish before running ${deployCmd}`
                                : `Waiting for active sprints to finish before promoting ${activeProject.default_branch} → ${relBranch}`)
                            }
                          >
                            <Loader2 className="w-3 h-3 animate-spin text-zinc-400" />
                            Batching {pending} {pending === 1 ? "update" : "updates"} for release…
                          </span>
                        );
                      }

                      if (pending > 0 || rStatus === "needs_attention") {
                        return (
                          <button
                            onClick={async () => {
                              setReleasingId(activeProject.id);
                              try {
                                await api.releaseProject(activeProject.id);
                                await refresh();
                              } finally {
                                setReleasingId("");
                              }
                            }}
                            className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-semibold transition ${
                              rStatus === "needs_attention"
                                ? "border border-rose-500/40 bg-rose-500/10 text-rose-200 hover:bg-rose-500/20"
                                : "bg-zinc-100 text-zinc-950 hover:bg-white"
                            }`}
                            title={
                              activeProject.release_error ||
                              (isBranchRelease
                                ? `Promote ${activeProject.default_branch} to ${relBranch}`
                                : `Run ${deployCmd}`)
                            }
                          >
                            {rStatus === "needs_attention"
                              ? "Retry Release"
                              : pending > 0
                              ? `Release (${pending})`
                              : "Release"}
                          </button>
                        );
                      }

                      return (
                        <span
                          className="rounded-lg border border-zinc-800/80 bg-zinc-950/60 px-2.5 py-1.5 text-xs text-zinc-500"
                          title={
                            isBranchRelease
                              ? `${activeProject.default_branch} → ${relBranch} up to date`
                              : `${deployCmd} up to date`
                          }
                        >
                          Production up to date
                        </span>
                      );
                    })()}
                    <button
                      onClick={() => setEditingProject(activeProject)}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-800 bg-zinc-900 px-3 py-1.5 text-xs text-zinc-300 hover:bg-zinc-800"
                    >
                      <SlidersHorizontal className="w-3.5 h-3.5" /> Settings
                    </button>
                  </div>
                )}
              </div>

              {/* Inline Open Questions Strip */}
              {openQuestions.length > 0 && (
                <div className="rounded-xl border border-amber-500/35 bg-amber-500/[0.04] p-4 space-y-3">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2 text-xs font-semibold text-amber-300 uppercase tracking-wider">
                      <HelpCircle className="w-3.5 h-3.5" />
                      Waiting on your answer ({openQuestions.length})
                    </div>
                    <span className="text-[11px] text-zinc-500">Click an option to reply immediately</span>
                  </div>
                  <div className="space-y-2.5">
                    {openQuestions.map((q) => (
                      <div key={q.id} className="rounded-lg border border-zinc-800/90 bg-[#111114] p-3.5 space-y-2.5">
                        <div className="flex items-center justify-between gap-2 text-xs">
                          <button
                            onClick={() => openTask(q.task_id)}
                            className="font-medium text-zinc-400 hover:text-zinc-200 truncate"
                          >
                            {q.project_name} · {q.task_title}
                          </button>
                          <span className="text-zinc-500 shrink-0">{timeAgo(q.created_at)}</span>
                        </div>
                        <div className="space-y-1">
                          <p className="text-sm font-medium text-zinc-100 leading-snug">{q.prompt}</p>
                          {q.why && (
                            <p className="text-xs text-zinc-400 leading-relaxed">{q.why}</p>
                          )}
                        </div>
                        {q.options.length > 0 && (
                          <div className="flex flex-wrap gap-2">
                            {q.options.map((opt) => {
                              const isRec = opt === q.recommended;
                              return (
                                <button
                                  key={opt}
                                  onClick={() => quickAnswer(q, opt)}
                                  className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-xs transition ${
                                    isRec
                                      ? "border-amber-400/45 bg-amber-400/10 text-amber-100 hover:bg-amber-400/20 hover:border-amber-400/70 font-medium"
                                      : "border-zinc-700/90 bg-zinc-900/90 text-zinc-200 hover:border-zinc-500 hover:bg-zinc-800"
                                  }`}
                                >
                                  <span>{opt}</span>
                                  {isRec && (
                                    <span className="rounded-full bg-amber-400/15 px-1.5 py-0.2 text-[10px] font-medium text-amber-300">
                                      Recommended
                                    </span>
                                  )}
                                </button>
                              );
                            })}
                          </div>
                        )}
                        <div className="flex gap-2 pt-0.5">
                          <input
                            value={inlineAnswers[q.id] || ""}
                            onChange={(e) => setInlineAnswers((p) => ({ ...p, [q.id]: e.target.value }))}
                            onKeyDown={(e) => {
                              if (e.key === "Enter") quickAnswer(q, inlineAnswers[q.id] || "");
                            }}
                            placeholder="Or type a custom answer..."
                            className="flex-1 rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-1.5 text-xs text-zinc-100 placeholder-zinc-600 focus:outline-none focus:border-amber-400"
                          />
                          <button
                            onClick={() => quickAnswer(q, inlineAnswers[q.id] || q.recommended || "")}
                            disabled={!(inlineAnswers[q.id] || "").trim() && !q.recommended}
                            className="rounded-lg bg-amber-400 px-3 py-1.5 text-xs font-semibold text-zinc-950 hover:bg-amber-300 disabled:opacity-40"
                          >
                            Reply
                          </button>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* Quick Composer */}
              {nav !== "needs_you" && (
                <TaskComposer
                  projects={projects}
                  selectedProjectId={activeProject?.id || null}
                  backends={data.backends}
                  settings={data.settings}
                  draft={composerDraft}
                  onDraftConsumed={consumeComposerDraftInApp}
                  onCreated={() => {
                    refresh();
                  }}
                  onQuickAsk={(opts) => {
                    openQuickAsk(opts).catch(() => {});
                  }}
                />
              )}

              {/* Live Parallel Swarm Deck */}
              {nav !== "needs_you" && (deckAgents.length > 0 || deckMissions.length > 0) && (
                <LiveSwarmDeck
                  activeAgents={deckAgents}
                  activeMissions={deckMissions}
                  taskById={taskById}
                  showProjectBadge={!activeProject}
                  liveTextByTask={liveTextByTask}
                  liveToolsByTask={liveToolsByTask}
                  lastToolByTask={lastToolByTask}
                  onInspect={openTask}
                  onStop={stopAgent}
                />
              )}

              {/* Filter & Search Bar */}
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-1 flex-wrap">
                  {[
                    { id: "all", label: "All" },
                    { id: "needs_you", label: "Needs You" },
                    { id: "active", label: "In Progress" },
                    { id: "ready", label: "Ready" },
                    { id: "shipped", label: "Published" },
                    { id: "failed", label: "Needs Attention" },
                    {
                      id: "archived",
                      label: archivedCountInView > 0 ? `Archived (${archivedCountInView})` : "Archived",
                    },
                  ].map((f) => (
                    <button
                      key={f.id}
                      onClick={() => setStatusFilter(f.id)}
                      className={`rounded-lg px-2.5 py-1 text-xs font-medium transition ${
                        statusFilter === f.id
                          ? "bg-zinc-800 text-zinc-100"
                          : "text-zinc-500 hover:text-zinc-300 hover:bg-zinc-900"
                      }`}
                    >
                      {f.label}
                    </button>
                  ))}
                </div>
                <div className="flex items-center gap-2">
                  {showArchiveOlderAction && (
                    <button
                      type="button"
                      onClick={archiveOlderPublished}
                      disabled={archivingOlder}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-800/90 bg-zinc-950/70 px-2.5 py-1 text-xs text-zinc-400 hover:text-zinc-200 hover:border-zinc-700 disabled:opacity-50 transition"
                      title="Move older published items to Archived without losing usage history"
                    >
                      {archivingOlder ? (
                        <Loader2 className="w-3 h-3 animate-spin" />
                      ) : (
                        <Archive className="w-3 h-3" />
                      )}
                      {unarchivedOlderPublished.length > 0 ? "Archive older" : "Archive published"}
                    </button>
                  )}
                  <div className="relative">
                    <Search className="w-3.5 h-3.5 text-zinc-500 absolute left-2.5 top-1/2 -translate-y-1/2" />
                    <input
                      value={search}
                      onChange={(e) => setSearch(e.target.value)}
                      placeholder="Filter tasks..."
                      className="rounded-lg border border-zinc-800 bg-zinc-950 pl-8 pr-3 py-1 text-xs text-zinc-200 placeholder-zinc-600 focus:outline-none focus:border-zinc-600 w-44 sm:w-56"
                    />
                  </div>
                </div>
              </div>

              {/* Tasks & Missions List */}
              {groupedRows.length === 0 ? (
                isDefaultAllView && (deckAgents.length > 0 || deckMissions.length > 0 || archivedAndOlderRows.length > 0) ? (
                  archivedAndOlderRows.length === 0 ? (
                    <div className="rounded-xl border border-zinc-800/70 bg-[#111114]/40 px-4 py-3 text-center text-xs text-zinc-500">
                      All active sprints are shown in progress above.
                    </div>
                  ) : null
                ) : (
                  <div className="rounded-xl border border-zinc-800/80 bg-[#111114]/60 p-10 text-center space-y-2">
                    <Sparkles className="w-6 h-6 text-zinc-600 mx-auto" />
                    <p className="text-sm text-zinc-300 font-medium">
                      {nav === "needs_you"
                        ? "Nothing waiting on you right now."
                        : statusFilter === "archived"
                        ? "No archived sprints yet."
                        : "No tasks yet."}
                    </p>
                    <p className="text-xs text-zinc-500">
                      {nav === "needs_you"
                        ? "Everything is running or published."
                        : statusFilter === "archived"
                        ? "Archived sprints stay out of your main feed while preserving all usage insights."
                        : "Describe what you want above to launch an agent in an isolated worktree."}
                    </p>
                  </div>
                )
              ) : isDefaultAllView && priorityRows.length > 0 && recentPublishedRows.length > 0 ? (
                <div className="space-y-4">
                  <div className="rounded-xl border border-zinc-800/90 bg-[#111114] divide-y divide-zinc-800/70 overflow-hidden">
                    {priorityRows.map((row) => renderTaskRowGroup(row))}
                  </div>
                  <div className="space-y-2">
                    <div className="flex items-center justify-between px-0.5">
                      <span className="text-xs font-medium text-zinc-400">Recently published</span>
                      <span className="text-[11px] text-zinc-500">Last 48 hours</span>
                    </div>
                    <div className="rounded-xl border border-zinc-800/90 bg-[#111114] divide-y divide-zinc-800/70 overflow-hidden">
                      {recentPublishedRows.map((row) => renderTaskRowGroup(row))}
                    </div>
                  </div>
                </div>
              ) : isDefaultAllView && priorityRows.length === 0 && recentPublishedRows.length > 0 ? (
                <div className="space-y-2">
                  <div className="flex items-center justify-between px-0.5">
                    <span className="text-xs font-medium text-zinc-400">Recently published</span>
                    <span className="text-[11px] text-zinc-500">Last 48 hours</span>
                  </div>
                  <div className="rounded-xl border border-zinc-800/90 bg-[#111114] divide-y divide-zinc-800/70 overflow-hidden">
                    {recentPublishedRows.map((row) => renderTaskRowGroup(row))}
                  </div>
                </div>
              ) : (
                <div className="rounded-xl border border-zinc-800/90 bg-[#111114] divide-y divide-zinc-800/70 overflow-hidden">
                  {groupedRows.map((row) => renderTaskRowGroup(row))}
                </div>
              )}

              {/* Collapsible Archived & Older Section on default All view */}
              {isDefaultAllView && archivedAndOlderRows.length > 0 && (
                <div className="space-y-2 pt-1">
                  <button
                    type="button"
                    onClick={() => setShowArchivedOlder((v) => !v)}
                    className="w-full flex items-center justify-between rounded-xl border border-zinc-800/80 bg-[#0d0d10] hover:border-zinc-700 px-3.5 py-2.5 text-xs text-zinc-400 hover:text-zinc-200 transition"
                  >
                    <span className="inline-flex items-center gap-2 font-medium">
                      {showArchivedOlder ? (
                        <ChevronDown className="w-3.5 h-3.5 text-zinc-500" />
                      ) : (
                        <ChevronRight className="w-3.5 h-3.5 text-zinc-500" />
                      )}
                      <Archive className="w-3.5 h-3.5 text-zinc-500" />
                      Archived & Older ({archivedAndOlderRows.length})
                    </span>
                    <span className="text-[11px] text-zinc-500">
                      {showArchivedOlder ? "Hide" : "Show"}
                    </span>
                  </button>

                  {showArchivedOlder && (
                    <div className="rounded-xl border border-zinc-800/80 bg-[#111114]/80 divide-y divide-zinc-800/60 overflow-hidden">
                      {archivedAndOlderRows.map((row) => renderTaskRowGroup(row, { muted: true }))}
                    </div>
                  )}
                </div>
              )}
            </div>
          </div>
        )}
      </div>

      {/* Modals */}
      {showNewProject && (
        <ProjectModal
          backends={data.backends}
          templates={data.templates}
          onClose={() => setShowNewProject(false)}
          onAdded={(proj, taskId) => {
            setShowNewProject(false);
            refresh();
            if (taskId) {
              openTask(taskId, proj.id);
            } else {
              openProject(proj.id);
            }
          }}
        />
      )}

      {editingProject && (
        <ProjectSettingsModal
          project={editingProject}
          backends={data.backends}
          onClose={() => setEditingProject(null)}
          onUpdated={refresh}
          onDeleted={() => {
            setEditingProject(null);
            navigate(HOME_ROUTE, { replace: true });
            refresh();
          }}
        />
      )}

      {showPalette && (
        <CommandPalette
          projects={projects}
          tasks={tasks}
          onClose={() => setShowPalette(false)}
          onSelectProject={openProject}
          onSelectTask={openTask}
          onOpenQuickAsk={(q) => {
            openQuickAsk({ question: q }).catch(() => {});
          }}
          onOpenNewProject={() => setShowNewProject(true)}
          onOpenSettings={() => {
            navigate({ nav: "settings", selectedProjectId: null, selectedTaskId: null });
          }}
        />
      )}

      <QuickAskDrawer
        open={askOpen}
        projects={projects}
        projectId={askProjectId || activeProject?.id || projects[0]?.id || ""}
        activeThread={activeAsk}
        history={askHistory}
        streamingText={activeAsk ? askLiveTextById[activeAsk.id] || "" : ""}
        liveTools={activeAsk ? askLiveToolsById[activeAsk.id] || [] : []}
        liveStatus={activeAsk ? askLiveStatusById[activeAsk.id] || null : null}
        onClose={() => setAskOpen(false)}
        onChangeProject={(pid) => {
          setAskProjectId(pid);
          if (activeAsk && activeAsk.project_id !== pid) {
            setActiveAsk(null);
          }
          refreshAskHistory();
        }}
        onSelectThread={selectAskThread}
        onNewThread={() => setActiveAsk(null)}
        onSubmitQuestion={(q, pid, tid) => submitQuickAsk(q, pid, tid)}
        onStop={stopAskThread}
        onDeleteThread={deleteAskThread}
        onTurnIntoSprint={turnAskIntoSprint}
      />
    </div>
  );
}
