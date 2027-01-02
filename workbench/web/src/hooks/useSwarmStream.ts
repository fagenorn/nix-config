import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api";
import { ACTIVE_STATUSES } from "../components/StatusBadge";
import type {
  AskLiveStatus,
  AskPhase,
  AskThread,
  AskTool,
  BootstrapData,
  Settings,
  SwarmEvent,
  ToolEvent,
} from "../types";

import {
  evaluateSettingsUpdate,
  extractTaskUpdatedStatus,
  PURGE_ON_TASK_STATUSES,
  reconcileBootstrapSettings,
  shouldRefreshOnStreamOpen,
  type SettingsVersionCursor,
  type SettingsVersionMeta,
} from "./streamHelpers";

const REFRESH_COALESCE_MS = 150;
const DELTA_FLUSH_MS = 80;
const MAX_LIVE_TEXT_CHARS = 65_536;

function capLiveText(text: string): string {
  return text.length > MAX_LIVE_TEXT_CHARS ? text.slice(-MAX_LIVE_TEXT_CHARS) : text;
}

export interface RefreshOpts {
  immediate?: boolean;
  bumpDetail?: boolean;
  forceBackends?: boolean;
}

export function useSwarmStream(selectedTaskId: string | null) {
  const [data, setData] = useState<BootstrapData | null>(null);
  const [connected, setConnected] = useState(false);
  const initialUiVersionRef = useRef<string | null>(null);
  const [updateAvailable, setUpdateAvailable] = useState(false);

  const [liveTextByTask, setLiveTextByTask] = useState<Record<string, string>>({});
  const [liveToolsByTask, setLiveToolsByTask] = useState<Record<string, ToolEvent[]>>({});
  const [lastToolByTask, setLastToolByTask] = useState<Record<string, ToolEvent>>({});
  const [refreshTick, setRefreshTick] = useState(0);

  const [activeAsk, setActiveAsk] = useState<AskThread | null>(null);
  const [askHistory, setAskHistory] = useState<AskThread[]>([]);
  const [askLiveTextById, setAskLiveTextById] = useState<Record<string, string>>({});
  const [askLiveToolsById, setAskLiveToolsById] = useState<Record<string, AskTool[]>>({});
  const [askLiveStatusById, setAskLiveStatusById] = useState<Record<string, AskLiveStatus>>({});

  const selectedTaskIdRef = useRef<string | null>(selectedTaskId);
  selectedTaskIdRef.current = selectedTaskId;
  const activeAskRef = useRef<AskThread | null>(activeAsk);
  activeAskRef.current = activeAsk;

  const requestSeqRef = useRef(0);
  const hasDataRef = useRef(false);
  const refreshInFlightRef = useRef<Promise<void> | null>(null);
  const refreshPendingRef = useRef(false);
  const refreshPendingImmediateRef = useRef(false);
  const refreshPendingBumpDetailRef = useRef(false);
  const refreshPendingForceBackendsRef = useRef(false);
  const refreshTimerRef = useRef<number | null>(null);
  const refreshWaitersRef = useRef<Array<() => void>>([]);
  const settingsCursorRef = useRef<SettingsVersionCursor>({ version: -1, epoch: "" });
  const settingsMutationSeqRef = useRef(0);
  const latestSettingsRef = useRef<Settings | null>(null);

  const pendingTaskDeltasRef = useRef<Map<string, string>>(new Map());
  const pendingAskDeltasRef = useRef<Map<string, { delta: string; startedAt: string }>>(new Map());
  const deltaFlushTimerRef = useRef<number | null>(null);
  const deltaFlushRafRef = useRef<number | null>(null);

  const askSubmitSeqRef = useRef(0);
  const askDoneTrackerRef = useRef<Map<string, { seq: number; thread?: AskThread }>>(new Map());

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

  const purgeTaskBuffers = useCallback((taskId: string, opts: { keepLastTool?: boolean } = {}) => {
    if (!taskId) return;
    pendingTaskDeltasRef.current.delete(taskId);
    setLiveTextByTask((prev) => {
      if (!(taskId in prev)) return prev;
      const next = { ...prev };
      delete next[taskId];
      return next;
    });
    setLiveToolsByTask((prev) => {
      if (!(taskId in prev)) return prev;
      const next = { ...prev };
      delete next[taskId];
      return next;
    });
    if (!opts.keepLastTool) {
      setLastToolByTask((prev) => {
        if (!(taskId in prev)) return prev;
        const next = { ...prev };
        delete next[taskId];
        return next;
      });
    }
  }, []);

  const purgeAskBuffers = useCallback((threadId: string) => {
    if (!threadId) return;
    pendingAskDeltasRef.current.delete(threadId);
    setAskLiveTextById((prev) => {
      if (!(threadId in prev)) return prev;
      const next = { ...prev };
      delete next[threadId];
      return next;
    });
    setAskLiveToolsById((prev) => {
      if (!(threadId in prev)) return prev;
      const next = { ...prev };
      delete next[threadId];
      return next;
    });
    setAskLiveStatusById((prev) => {
      if (!(threadId in prev)) return prev;
      const next = { ...prev };
      delete next[threadId];
      return next;
    });
  }, []);

  const flushPendingDeltas = useCallback(() => {
    if (pendingTaskDeltasRef.current.size > 0) {
      const batch = new Map(pendingTaskDeltasRef.current);
      pendingTaskDeltasRef.current.clear();
      setLiveTextByTask((prev) => {
        const next = { ...prev };
        for (const [tid, chunk] of batch.entries()) {
          next[tid] = capLiveText((next[tid] || "") + chunk);
        }
        return next;
      });
    }
    if (pendingAskDeltasRef.current.size > 0) {
      const batch = new Map(pendingAskDeltasRef.current);
      pendingAskDeltasRef.current.clear();
      setAskLiveTextById((prev) => {
        const next = { ...prev };
        for (const [tid, entry] of batch.entries()) {
          next[tid] = (next[tid] || "") + entry.delta;
        }
        return next;
      });
      setAskLiveStatusById((prev) => {
        const next = { ...prev };
        for (const [tid, entry] of batch.entries()) {
          next[tid] = {
            phase: "answering",
            started_at: prev[tid]?.started_at || entry.startedAt || new Date().toISOString(),
          };
        }
        return next;
      });
    }
  }, []);

  const scheduleDeltaFlush = useCallback(() => {
    if (deltaFlushTimerRef.current !== null || deltaFlushRafRef.current !== null) return;
    deltaFlushTimerRef.current = window.setTimeout(() => {
      deltaFlushTimerRef.current = null;
      deltaFlushRafRef.current = requestAnimationFrame(() => {
        deltaFlushRafRef.current = null;
        flushPendingDeltas();
      });
    }, DELTA_FLUSH_MS);
  }, [flushPendingDeltas]);

  const applySettings = useCallback((nextSettings: Settings, meta?: SettingsVersionMeta) => {
    const decision = evaluateSettingsUpdate(settingsCursorRef.current, meta);
    if (!decision.apply) return;
    settingsCursorRef.current = decision.nextCursor;
    settingsMutationSeqRef.current += 1;
    latestSettingsRef.current = nextSettings;
    setData((prev) => (prev ? { ...prev, settings: nextSettings } : prev));
  }, []);

  const executeBootstrap = useCallback(
    (bumpDetail: boolean, forceBackends = false): Promise<void> => {
      const waiters = refreshWaitersRef.current;
      refreshWaitersRef.current = [];
      const seq = ++requestSeqRef.current;
      const startedSettingsMutationSeq = settingsMutationSeqRef.current;

      const p = (async () => {
        try {
          const boot = await api.bootstrap(forceBackends);
          if (seq !== requestSeqRef.current) return;
          checkUiVersion(boot.ui_version);
          hasDataRef.current = true;
          const reconciled = reconcileBootstrapSettings(latestSettingsRef.current, boot.settings, {
            cursor: settingsCursorRef.current,
            bootMeta: {
              version: boot.settings_version,
              epoch: boot.settings_epoch,
            },
            startedMutationSeq: startedSettingsMutationSeq,
            currentMutationSeq: settingsMutationSeqRef.current,
          });
          settingsCursorRef.current = reconciled.nextCursor;
          latestSettingsRef.current = reconciled.settings;
          setData(
            reconciled.preservedPrevious
              ? { ...boot, settings: reconciled.settings }
              : boot
          );
          if (bumpDetail) {
            setRefreshTick((t) => t + 1);
          }
          const activeIds = new Set(
            boot.tasks.filter((t) => ACTIVE_STATUSES.includes(t.status)).map((t) => t.id)
          );
          setLiveTextByTask((prev) => {
            let changed = false;
            const next: Record<string, string> = {};
            for (const [k, v] of Object.entries(prev)) {
              if (activeIds.has(k)) next[k] = v;
              else changed = true;
            }
            return changed ? next : prev;
          });
          setLiveToolsByTask((prev) => {
            let changed = false;
            const next: Record<string, ToolEvent[]> = {};
            for (const [k, v] of Object.entries(prev)) {
              if (activeIds.has(k)) next[k] = v;
              else changed = true;
            }
            return changed ? next : prev;
          });
          setLastToolByTask((prev) => {
            let changed = false;
            const next: Record<string, ToolEvent> = {};
            for (const [k, v] of Object.entries(prev)) {
              if (activeIds.has(k)) next[k] = v;
              else changed = true;
            }
            return changed ? next : prev;
          });
        } catch {
          // keep existing state on transient hiccup
        } finally {
          refreshInFlightRef.current = null;
          for (const resolve of waiters) resolve();
          if (refreshPendingRef.current) {
            refreshPendingRef.current = false;
            const runNow = refreshPendingImmediateRef.current;
            refreshPendingImmediateRef.current = false;
            if (runNow) {
              if (refreshTimerRef.current !== null) {
                window.clearTimeout(refreshTimerRef.current);
                refreshTimerRef.current = null;
              }
              const shouldBump = refreshPendingBumpDetailRef.current;
              const shouldForceBackends = refreshPendingForceBackendsRef.current;
              refreshPendingBumpDetailRef.current = false;
              refreshPendingForceBackendsRef.current = false;
              void executeBootstrap(shouldBump, shouldForceBackends);
            } else if (refreshTimerRef.current === null) {
              refreshTimerRef.current = window.setTimeout(() => {
                refreshTimerRef.current = null;
                const shouldBump = refreshPendingBumpDetailRef.current;
                const shouldForceBackends = refreshPendingForceBackendsRef.current;
                refreshPendingBumpDetailRef.current = false;
                refreshPendingForceBackendsRef.current = false;
                void executeBootstrap(shouldBump, shouldForceBackends);
              }, REFRESH_COALESCE_MS);
            }
          }
        }
      })();

      refreshInFlightRef.current = p;
      return p;
    },
    [checkUiVersion]
  );

  const refresh = useCallback(
    (opts: RefreshOpts = {}): Promise<void> => {
      const immediate = opts.immediate ?? false;
      const bumpDetail = opts.bumpDetail ?? immediate;
      const forceBackends = opts.forceBackends ?? false;

      if (refreshInFlightRef.current) {
        refreshPendingRef.current = true;
        if (immediate) refreshPendingImmediateRef.current = true;
        if (bumpDetail) refreshPendingBumpDetailRef.current = true;
        if (forceBackends) refreshPendingForceBackendsRef.current = true;
        return new Promise<void>((resolve) => {
          refreshWaitersRef.current.push(resolve);
        });
      }

      if (immediate) {
        if (refreshTimerRef.current !== null) {
          window.clearTimeout(refreshTimerRef.current);
          refreshTimerRef.current = null;
        }
        const mergedBump = bumpDetail || refreshPendingBumpDetailRef.current;
        const mergedForceBackends = forceBackends || refreshPendingForceBackendsRef.current;
        refreshPendingBumpDetailRef.current = false;
        refreshPendingForceBackendsRef.current = false;
        return executeBootstrap(mergedBump, mergedForceBackends);
      }

      if (bumpDetail) {
        refreshPendingBumpDetailRef.current = true;
      }
      if (forceBackends) {
        refreshPendingForceBackendsRef.current = true;
      }
      if (refreshTimerRef.current === null) {
        refreshTimerRef.current = window.setTimeout(() => {
          refreshTimerRef.current = null;
          const shouldBump = refreshPendingBumpDetailRef.current;
          const shouldForceBackends = refreshPendingForceBackendsRef.current;
          refreshPendingBumpDetailRef.current = false;
          refreshPendingForceBackendsRef.current = false;
          void executeBootstrap(shouldBump, shouldForceBackends);
        }, REFRESH_COALESCE_MS);
      }
      return new Promise<void>((resolve) => {
        refreshWaitersRef.current.push(resolve);
      });
    },
    [executeBootstrap]
  );

  const refreshAskHistory = useCallback(async (projectId?: string) => {
    try {
      const res = await api.listAsks(projectId || undefined, 50);
      setAskHistory(res.asks);
    } catch {
      // ignore transient errors
    }
  }, []);

  const reconcileRunningAsk = useCallback(() => {
    const runningAsk = activeAskRef.current;
    if (runningAsk && runningAsk.status === "running") {
      api
        .getAsk(runningAsk.id)
        .then((r) => {
          if (r.ask.status !== "running") {
            purgeAskBuffers(r.ask.id);
          }
          setActiveAsk((prev) => (prev && prev.id === r.ask.id ? r.ask : prev));
        })
        .catch(() => {});
    }
    void refreshAskHistory();
  }, [purgeAskBuffers, refreshAskHistory]);

  const submitQuickAsk = useCallback(
    async (
      question: string,
      projectId: string,
      threadId?: string,
      opts?: { backend?: string; model?: string }
    ): Promise<AskThread> => {
      const submitSeq = ++askSubmitSeqRef.current;
      const res = await api.ask({
        project_id: threadId ? undefined : projectId,
        thread_id: threadId,
        question,
        backend: opts?.backend,
        model: opts?.model,
      });
      const tid = res.ask.id;

      const doneRecord = askDoneTrackerRef.current.get(tid);
      const alreadyDoneViaSse = Boolean(doneRecord && doneRecord.seq >= submitSeq);

      if (alreadyDoneViaSse) {
        if (doneRecord?.thread) {
          setActiveAsk(doneRecord.thread);
        } else {
          api
            .getAsk(tid)
            .then((r) => setActiveAsk((prev) => (!prev || prev.id === tid ? r.ask : prev)))
            .catch(() => {});
        }
      } else {
        setActiveAsk((prev) => {
          if (
            prev &&
            prev.id === tid &&
            prev.status !== "running" &&
            res.ask.status === "running" &&
            (prev.messages?.length || 0) > (res.ask.messages?.length || 0)
          ) {
            return prev;
          }
          return res.ask;
        });
        setAskLiveTextById((prev) => (prev[tid] !== undefined ? prev : { ...prev, [tid]: "" }));
        setAskLiveToolsById((prev) => (prev[tid] !== undefined ? prev : { ...prev, [tid]: [] }));
        setAskLiveStatusById((prev) =>
          prev[tid] !== undefined
            ? prev
            : { ...prev, [tid]: { phase: "searching", started_at: new Date().toISOString() } }
        );
      }
      void refreshAskHistory();
      return res.ask;
    },
    [refreshAskHistory]
  );

  useEffect(() => {
    return () => {
      if (refreshTimerRef.current !== null) {
        window.clearTimeout(refreshTimerRef.current);
        refreshTimerRef.current = null;
      }
      if (deltaFlushTimerRef.current !== null) {
        window.clearTimeout(deltaFlushTimerRef.current);
        deltaFlushTimerRef.current = null;
      }
      if (deltaFlushRafRef.current !== null) {
        cancelAnimationFrame(deltaFlushRafRef.current);
        deltaFlushRafRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    const es = new EventSource("/api/events");
    let hasOpenedOnce = false;
    es.onopen = () => {
      setConnected(true);
      if (hasOpenedOnce) {
        settingsCursorRef.current = { version: -1, epoch: "" };
      }
      if (shouldRefreshOnStreamOpen(hasOpenedOnce, hasDataRef.current)) {
        void refresh({ immediate: true, bumpDetail: true });
        reconcileRunningAsk();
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
        if (ev.kind === "server.resync") {
          void refresh({ bumpDetail: true });
          reconcileRunningAsk();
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
            const existing = pendingAskDeltasRef.current.get(tid);
            pendingAskDeltasRef.current.set(tid, {
              delta: (existing?.delta || "") + delta,
              startedAt: existing?.startedAt || startedAt,
            });
            scheduleDeltaFlush();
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
            askDoneTrackerRef.current.set(tid, {
              seq: askSubmitSeqRef.current,
              thread: updatedThread,
            });
            purgeAskBuffers(tid);
            if (updatedThread) {
              setActiveAsk((prev) => (prev && prev.id === tid ? updatedThread : prev));
            } else {
              api
                .getAsk(tid)
                .then((r) => setActiveAsk((prev) => (prev && prev.id === tid ? r.ask : prev)))
                .catch(() => {});
            }
          }
          void refreshAskHistory();
          return;
        }
        if (ev.kind === "ask.deleted") {
          const tid = String(ev.payload.thread_id || "");
          if (tid) {
            askDoneTrackerRef.current.delete(tid);
            purgeAskBuffers(tid);
            setAskHistory((prev) => prev.filter((a) => a.id !== tid));
            setActiveAsk((prev) => (prev && prev.id === tid ? null : prev));
          }
          return;
        }
        if (ev.kind === "stream.delta") {
          const delta = String(ev.payload.delta || "");
          if (delta && ev.task_id) {
            const cur = pendingTaskDeltasRef.current.get(ev.task_id) || "";
            pendingTaskDeltasRef.current.set(ev.task_id, capLiveText(cur + delta));
            scheduleDeltaFlush();
          }
          return;
        }
        if (ev.kind === "stream.tool") {
          const tool = ev.payload as unknown as ToolEvent;
          if (ev.task_id) {
            setLastToolByTask((prev) => ({ ...prev, [ev.task_id]: tool }));
            setLiveToolsByTask((prev) => {
              const cur = prev[ev.task_id] || [];
              if (tool.state !== "ACTIVE") {
                const nextList = [...cur];
                let removed = false;
                for (let i = nextList.length - 1; i >= 0; i -= 1) {
                  if (nextList[i].state === "ACTIVE" && nextList[i].name === tool.name) {
                    nextList.splice(i, 1);
                    removed = true;
                    break;
                  }
                }
                const cleaned = (removed ? nextList : nextList.filter((t) => t.state !== "ACTIVE")).filter(
                  (t) => t.state === "ACTIVE"
                );
                if (cleaned.length === 0) {
                  if (!(ev.task_id in prev)) return prev;
                  const next = { ...prev };
                  delete next[ev.task_id];
                  return next;
                }
                return { ...prev, [ev.task_id]: cleaned };
              }
              return { ...prev, [ev.task_id]: [...cur.filter((t) => t.state === "ACTIVE").slice(-15), tool] };
            });
            if (tool.state !== "ACTIVE" && ev.task_id === selectedTaskIdRef.current) {
              setRefreshTick((t) => t + 1);
            }
          }
          return;
        }
        if (ev.kind === "task.deleted") {
          if (ev.task_id) {
            purgeTaskBuffers(ev.task_id);
          }
          void refresh({ bumpDetail: ev.task_id === selectedTaskIdRef.current });
          return;
        }
        if (ev.kind === "message.created" || ev.kind === "task.updated") {
          if (ev.task_id) {
            if (ev.kind === "message.created") {
              pendingTaskDeltasRef.current.delete(ev.task_id);
              setLiveTextByTask((prev) => {
                if (!(ev.task_id in prev)) return prev;
                const next = { ...prev };
                delete next[ev.task_id];
                return next;
              });
            } else {
              const nextStatus = extractTaskUpdatedStatus(ev.payload);
              if (PURGE_ON_TASK_STATUSES.has(nextStatus)) {
                purgeTaskBuffers(ev.task_id);
              }
            }
          }
          const isSelectedTask = Boolean(ev.task_id && ev.task_id === selectedTaskIdRef.current);
          void refresh({ bumpDetail: isSelectedTask || !ev.task_id });
          return;
        }
        if (ev.kind === "settings.updated") {
          const nextSettings = ev.payload.settings as Settings | undefined;
          if (nextSettings && typeof nextSettings === "object") {
            applySettings(nextSettings, {
              version:
                typeof ev.payload.settings_version === "number"
                  ? ev.payload.settings_version
                  : undefined,
              epoch:
                typeof ev.payload.settings_epoch === "string"
                  ? ev.payload.settings_epoch
                  : undefined,
            });
            return;
          }
          void refresh({ bumpDetail: false });
          return;
        }
        const affectsSelected = !ev.task_id || ev.task_id === selectedTaskIdRef.current;
        void refresh({ bumpDetail: affectsSelected });
      } catch {
        // ignore parse issues
      }
    };

    const kinds = [
      "server.hello",
      "server.resync",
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
  }, [
    applySettings,
    refresh,
    refreshAskHistory,
    reconcileRunningAsk,
    checkUiVersion,
    purgeAskBuffers,
    purgeTaskBuffers,
    scheduleDeltaFlush,
  ]);

  return {
    data,
    connected,
    updateAvailable,
    liveTextByTask,
    liveToolsByTask,
    lastToolByTask,
    refreshTick,
    activeAsk,
    setActiveAsk,
    askHistory,
    setAskHistory,
    askLiveTextById,
    askLiveToolsById,
    askLiveStatusById,
    applySettings,
    refresh,
    refreshAskHistory,
    submitQuickAsk,
  };
}
