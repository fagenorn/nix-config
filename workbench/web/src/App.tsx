import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Archive,
  ChevronDown,
  ChevronRight,
  GitBranch,
  Loader2,
  Menu,
  RefreshCw,
  Search,
  SlidersHorizontal,
  Sparkles,
  X,
} from "lucide-react";
import { api } from "./api";
import { AppSidebar } from "./components/AppSidebar";
import { CommandPalette } from "./components/CommandPalette";
import { InsightsView } from "./components/InsightsView";
import { LiveSwarmDeck } from "./components/LiveSwarmDeck";
import { OpenQuestionsStrip } from "./components/OpenQuestionsStrip";
import { ProjectModal } from "./components/ProjectModal";
import { ProjectReleaseControl } from "./components/ProjectReleaseControl";
import { ProjectSettingsModal } from "./components/ProjectSettingsModal";
import { QuickAskDrawer } from "./components/QuickAskDrawer";
import { SettingsView } from "./components/SettingsView";
import { SwarmLogo } from "./components/SwarmLogo";
import {
  ACTIVE_STATUSES,
  LIVE_AGENT_STATUSES,
  NEEDS_YOU_STATUSES,
} from "./components/StatusBadge";
import { TaskComposer } from "./components/TaskComposer";
import { TaskDetail } from "./components/TaskDetail";
import { TaskRowItem, type TaskRowGroup } from "./components/TaskRowItem";
import { matchesStarterSearch } from "./components/starter";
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
        p.release_status === "deploying" ||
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
  const openQuestions = data.open_questions.filter((q) => {
    if (q.answer || q.task_archived) return false;
    if (q.task_status && ["stopped", "failed", "cancelled", "shipped"].includes(q.task_status)) return false;
    const t = taskById.get(q.task_id);
    if (t && (t.archived || ["stopped", "failed", "cancelled", "shipped"].includes(t.status))) return false;
    return true;
  });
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
      if (
        !t.title.toLowerCase().includes(s) &&
        !(t.project_name || "").toLowerCase().includes(s) &&
        !matchesStarterSearch(s, t.created_by, data.actor)
      ) {
        return false;
      }
    }
    return true;
  };

  // Build grouped list: top-level tasks/missions (with nested child workers) + any orphan child tasks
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
    await refresh();
  }

  async function quickAnswerBatch(taskId: string, answers: Record<string, string>) {
    if (!Object.keys(answers).length) return;
    await api.answerQuestions(taskId, answers);
    setInlineAnswers((p) => {
      const n = { ...p };
      for (const qid of Object.keys(answers)) {
        delete n[qid];
      }
      return n;
    });
    await refresh();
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

  function renderTaskRowGroup(group: TaskRowGroup, opts?: { muted?: boolean }) {
    return (
      <TaskRowItem
        key={group.task.id}
        group={group}
        currentActor={data?.actor || "owner"}
        muted={opts?.muted}
        showProjectBadge={!activeProject}
        isCollapsed={Boolean(collapsedMissions[group.task.id])}
        isBusyArchive={archivingId === group.task.id}
        onToggleCollapse={toggleMissionCollapse}
        onToggleArchive={toggleArchive}
        onOpenTask={openTask}
      />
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

  async function turnAskIntoSprint(thread: AskThread, instructions?: string) {
    const res = await api.turnAskIntoSprint(thread.id, {
      instructions: instructions?.trim() || undefined,
    });
    setAskOpen(false);
    refresh();
    const projectCtx =
      nav === "project" && selectedProjectId === res.task.project_id
        ? selectedProjectId
        : null;
    openTask(res.task.id, projectCtx);
  }

  const sidebarContent = (
    <AppSidebar
      hostname={data.host.hostname}
      actor={data.actor}
      defaultBackend={data.settings.default_backend}
      connected={connected}
      nav={nav}
      selectedProjectId={selectedProjectId}
      selectedTaskId={selectedTaskId}
      needsYouCount={needsYouTasks.length}
      globalSwarmingCount={globalSwarmingCount}
      totalTaskCount={tasks.length}
      projects={projects}
      quotas={quotas}
      onNavigateNeedsYou={() => {
        navigate({ nav: "needs_you", selectedProjectId: null, selectedTaskId: null });
        setSidebarOpen(false);
      }}
      onNavigateAll={() => {
        navigate(HOME_ROUTE);
        setSidebarOpen(false);
      }}
      onNavigateInsights={() => {
        navigate({ nav: "insights", selectedProjectId: null, selectedTaskId: null });
        setSidebarOpen(false);
      }}
      onNavigateSettings={() => {
        navigate({ nav: "settings", selectedProjectId: null, selectedTaskId: null });
        setSidebarOpen(false);
      }}
      onOpenProject={openProject}
      onOpenNewProject={() => setShowNewProject(true)}
      onOpenPalette={() => setShowPalette(true)}
    />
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
            currentActor={data.actor}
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
            <InsightsView projects={projects} currentActor={data.actor} onSelectTask={openTask} />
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
                    <ProjectReleaseControl
                      project={activeProject}
                      isTriggering={releasingId === activeProject.id}
                      clockMs={releaseClockMs}
                      onTriggerRelease={async (pid) => {
                        setReleasingId(pid);
                        try {
                          await api.releaseProject(pid);
                          await refresh();
                        } finally {
                          setReleasingId("");
                        }
                      }}
                    />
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
              <OpenQuestionsStrip
                questions={openQuestions}
                inlineAnswers={inlineAnswers}
                onChangeAnswer={(qid, val) => setInlineAnswers((p) => ({ ...p, [qid]: val }))}
                onAnswer={quickAnswer}
                onAnswerBatch={quickAnswerBatch}
                onOpenTask={openTask}
              />

              {/* Quick Composer */}
              {nav !== "needs_you" && (
                <TaskComposer
                  projects={projects}
                  selectedProjectId={activeProject?.id || null}
                  backends={data.backends}
                  settings={data.settings}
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
                  currentActor={data.actor}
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
          currentActor={data.actor}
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
