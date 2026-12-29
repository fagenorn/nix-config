export type NavMode = "all" | "needs_you" | "project" | "insights" | "settings";

export interface RouteState {
  nav: NavMode;
  selectedProjectId: string | null;
  selectedTaskId: string | null;
}

interface SwarmHistoryState {
  swarmIdx: number;
}

export const HOME_ROUTE: RouteState = {
  nav: "all",
  selectedProjectId: null,
  selectedTaskId: null,
};

export function safeDecodeSegment(raw: string): string | null {
  try {
    const decoded = decodeURIComponent(raw).trim();
    if (!decoded || decoded.includes("/") || decoded.includes("\\") || decoded.includes("..")) {
      return null;
    }
    return decoded;
  } catch {
    return null;
  }
}

/** Parse a pathname + optional search string into canonical Swarm route state. */
export function parseRoute(pathname: string, search = ""): RouteState {
  const normalized = pathname.length > 1 ? pathname.replace(/\/+$/, "") : pathname || "/";

  if (normalized === "/" || normalized === "") {
    return { ...HOME_ROUTE };
  }
  if (normalized === "/needs-you") {
    return { nav: "needs_you", selectedProjectId: null, selectedTaskId: null };
  }
  if (normalized === "/insights") {
    return { nav: "insights", selectedProjectId: null, selectedTaskId: null };
  }
  if (normalized === "/settings") {
    return { nav: "settings", selectedProjectId: null, selectedTaskId: null };
  }

  const projectMatch = normalized.match(/^\/projects\/([^/]+)$/);
  if (projectMatch) {
    const pid = safeDecodeSegment(projectMatch[1]);
    if (pid) {
      return { nav: "project", selectedProjectId: pid, selectedTaskId: null };
    }
    return { ...HOME_ROUTE };
  }

  const taskMatch = normalized.match(/^\/tasks\/([^/]+)$/);
  if (taskMatch) {
    const tid = safeDecodeSegment(taskMatch[1]);
    if (tid) {
      const params = new URLSearchParams(search);
      const rawPid = params.get("project");
      const pid = rawPid ? safeDecodeSegment(rawPid) : null;
      return {
        nav: pid ? "project" : "all",
        selectedProjectId: pid,
        selectedTaskId: tid,
      };
    }
    return { ...HOME_ROUTE };
  }

  // Unknown path -> fall back cleanly to Activity (/)
  return { ...HOME_ROUTE };
}

/** Serialize a Swarm route state into a clean URL path (+ optional ?project= query). */
export function routeToUrl(route: RouteState): string {
  if (route.selectedTaskId) {
    const base = `/tasks/${encodeURIComponent(route.selectedTaskId)}`;
    if (route.selectedProjectId) {
      const params = new URLSearchParams({ project: route.selectedProjectId });
      return `${base}?${params.toString()}`;
    }
    return base;
  }

  switch (route.nav) {
    case "needs_you":
      return "/needs-you";
    case "insights":
      return "/insights";
    case "settings":
      return "/settings";
    case "project":
      return route.selectedProjectId
        ? `/projects/${encodeURIComponent(route.selectedProjectId)}`
        : "/";
    case "all":
    default:
      return "/";
  }
}

export function readCurrentRoute(): RouteState {
  return parseRoute(window.location.pathname, window.location.search);
}

export function getCurrentUrl(): string {
  return `${window.location.pathname}${window.location.search}`;
}

export function getHistoryIndex(): number {
  const st = window.history.state as Partial<SwarmHistoryState> | null;
  return typeof st?.swarmIdx === "number" && Number.isFinite(st.swarmIdx) ? st.swarmIdx : 0;
}

/** Ensure the initial browser history entry carries a swarmIdx marker and canonical URL. */
export function syncInitialHistory(route: RouteState): void {
  const canonicalUrl = routeToUrl(route);
  const st = window.history.state as Partial<SwarmHistoryState> | null;
  const hasIdx = typeof st?.swarmIdx === "number" && Number.isFinite(st.swarmIdx);
  if (!hasIdx || getCurrentUrl() !== canonicalUrl) {
    const nextState: SwarmHistoryState = { swarmIdx: hasIdx ? st!.swarmIdx! : 0 };
    window.history.replaceState(nextState, "", canonicalUrl);
  }
}

/** Push or replace a browser history entry, skipping duplicate identical URLs on push. */
export function commitHistory(route: RouteState, opts: { replace?: boolean } = {}): void {
  const targetUrl = routeToUrl(route);
  const currentUrl = getCurrentUrl();
  const currentIdx = getHistoryIndex();

  if (opts.replace) {
    const nextState: SwarmHistoryState = { swarmIdx: currentIdx };
    window.history.replaceState(nextState, "", targetUrl);
    return;
  }

  if (targetUrl === currentUrl) {
    return;
  }

  const nextState: SwarmHistoryState = { swarmIdx: currentIdx + 1 };
  window.history.pushState(nextState, "", targetUrl);
}

export function canGoBackInApp(): boolean {
  return getHistoryIndex() > 0;
}

/** Build a clean, contextual document.title for the active Swarm view. */
export function formatDocumentTitle(
  route: RouteState,
  ctx: { taskTitle?: string | null; projectName?: string | null } = {}
): string {
  if (route.selectedTaskId) {
    const title = ctx.taskTitle?.trim();
    return title ? `${title} · Swarm` : "Swarm";
  }
  switch (route.nav) {
    case "needs_you":
      return "Needs You · Swarm";
    case "insights":
      return "Usage & Insights · Swarm";
    case "settings":
      return "Settings & Backends · Swarm";
    case "project": {
      const name = ctx.projectName?.trim();
      return name ? `${name} · Swarm` : "Swarm";
    }
    case "all":
    default:
      return "Swarm";
  }
}
