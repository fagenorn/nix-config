import type { AskThread } from "../types";

const QUESTION_PREFIX_RE =
  /^(?:how\s+many|show\s+me|tell\s+me|how|what|who|where|when|why|is|are|does|did|explain|list)(?:'s)?(?:\s|$)/i;

const ACTION_MUTATION_RE =
  /\b(?:fix|add|build|implement|change|update|create|remove|delete|refactor|redesign|deploy|ship|migrate|make\s+it)\b/i;

const QUICK_ASK_CONTEXT_MARKER_RE = /^context from quick ask:/im;

export type ComposerDraftSource = "quick_ask";

export interface ComposerDraft {
  text: string;
  projectId?: string;
  nonce: number;
  /** Lock composer routing to sprint submission so question detection never bounces back to Quick Ask. */
  forceSprint?: boolean;
  source?: ComposerDraftSource;
  sourceThreadId?: string;
  sourceTitle?: string;
}

export interface SprintHandoffContext {
  source: ComposerDraftSource;
  threadId?: string;
  title?: string;
}

export type ComposerPrimaryAction = "sprint" | "ask";

export interface ComposerRoutingState {
  questionDetected: boolean;
  primaryAction: ComposerPrimaryAction;
  sprintLocked: boolean;
}

/**
 * Deterministic read-only question detector for smart composer routing.
 * Returns true when the prompt clearly asks a read-only question and does NOT
 * request code modifications, deployments, or carry a Quick Ask handoff context.
 */
export function looksLikeQuestion(text: string): boolean {
  const trimmed = (text || "").trim();
  if (!trimmed) return false;
  if (QUICK_ASK_CONTEXT_MARKER_RE.test(trimmed)) return false;
  if (ACTION_MUTATION_RE.test(trimmed)) return false;
  return trimmed.endsWith("?") || QUESTION_PREFIX_RE.test(trimmed);
}

/**
 * Resolve whether the primary composer action should launch a sprint or Quick Ask.
 * When locked into sprint mode (e.g. converted from Quick Ask), question detection
 * is always bypassed so submitting launches a sprint instead of bouncing back.
 */
export function resolveComposerRouting(opts: {
  prompt: string;
  attachmentCount: number;
  sprintLocked: boolean;
}): ComposerRoutingState {
  if (opts.sprintLocked) {
    return {
      questionDetected: false,
      primaryAction: "sprint",
      sprintLocked: true,
    };
  }
  const questionDetected = opts.attachmentCount === 0 && looksLikeQuestion(opts.prompt);
  return {
    questionDetected,
    primaryAction: questionDetected ? "ask" : "sprint",
    sprintLocked: false,
  };
}

/**
 * Resolve Cmd/Ctrl+Enter (primary action) vs Cmd/Ctrl+Shift+Enter (alternate action).
 */
export function resolveComposerShortcutAction(
  routing: ComposerRoutingState,
  shiftKey: boolean
): ComposerPrimaryAction {
  if (shiftKey) {
    return routing.primaryAction === "ask" ? "sprint" : "ask";
  }
  return routing.primaryAction;
}

/**
 * Build a sprint-locked composer draft from a Quick Ask Q&A thread.
 */
export function buildSprintDraftFromAskThread(
  thread: Pick<AskThread, "id" | "project_id" | "title" | "messages">,
  nonce = Date.now()
): ComposerDraft {
  const msgs = thread.messages || [];
  const userQs = msgs
    .filter((m) => m.role === "user")
    .map((m) => m.content.trim())
    .filter(Boolean);
  const lastAns =
    [...msgs]
      .reverse()
      .find((m) => m.role === "assistant" && m.content.trim().length > 0)
      ?.content.trim() || "";

  const parts: string[] = [];
  if (userQs.length > 0) {
    parts.push(userQs.join("\n\n"));
  } else if (thread.title?.trim()) {
    parts.push(thread.title.trim());
  }
  if (lastAns) {
    const clipped = lastAns.length > 1600 ? `${lastAns.slice(0, 1600)}…` : lastAns;
    parts.push(`Context from Quick Ask:\n${clipped}`);
  }

  return {
    text: parts.join("\n\n"),
    projectId: thread.project_id,
    nonce,
    forceSprint: true,
    source: "quick_ask",
    sourceThreadId: thread.id,
    sourceTitle: (thread.title || userQs[0] || "").trim() || undefined,
  };
}

export interface DraftConsumptionResult {
  applied: boolean;
  nextConsumedNonce: number | null;
  nextPrompt?: string;
  nextProjectId?: string;
  nextHandoff?: SprintHandoffContext | null;
}

/**
 * Single-shot draft consumption guard so a pre-filled sprint draft is applied
 * exactly once and never re-injected on project switches or remounts.
 */
export function consumeComposerDraft(
  draft: ComposerDraft | null | undefined,
  lastConsumedNonce: number | null,
  selectedProjectId: string | null
): DraftConsumptionResult {
  if (!draft || draft.nonce === lastConsumedNonce) {
    return { applied: false, nextConsumedNonce: lastConsumedNonce };
  }

  return {
    applied: true,
    nextConsumedNonce: draft.nonce,
    nextPrompt: draft.text,
    nextProjectId: draft.projectId && !selectedProjectId ? draft.projectId : undefined,
    nextHandoff: draft.forceSprint
      ? {
          source: draft.source ?? "quick_ask",
          threadId: draft.sourceThreadId,
          title: draft.sourceTitle,
        }
      : null,
  };
}
