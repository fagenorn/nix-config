export type StarterKind = "self" | "person" | "owner" | "automation";

export type StarterTone =
  | "self"
  | "owner"
  | "automation"
  | "sky"
  | "violet"
  | "teal"
  | "indigo"
  | "pink"
  | "cyan";

export interface StarterInfo {
  kind: StarterKind;
  /** Readable label for list rows (e.g. "You", "Alice Smith", "Owner", "Release") */
  label: string;
  /** Compact label for single-line strips (e.g. "You", "Alice S.", "Owner", "Release") */
  shortLabel: string;
  /** Descriptive label for detail headers (e.g. "You", "Alice Smith", "Owner", "Automated release") */
  detailLabel: string;
  /** 1-2 letter uppercase monogram for human starters; empty string for automation */
  initials: string;
  /** Full identity tooltip shown on hover */
  tooltip: string;
  /** Trimmed raw created_by value */
  raw: string;
  /** Deterministic visual tone avoiding status-semantic colors (amber/rose/emerald) */
  tone: StarterTone;
  /** True when the starter matches the currently viewing user */
  isCurrentUser: boolean;
}

const PERSON_TONES: readonly Exclude<StarterTone, "self" | "owner" | "automation">[] = [
  "sky",
  "violet",
  "teal",
  "indigo",
  "pink",
  "cyan",
];

function hashString(input: string): number {
  let hash = 2166136261;
  for (let i = 0; i < input.length; i += 1) {
    hash ^= input.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  return hash >>> 0;
}

function pickPersonTone(normalizedIdentity: string): Exclude<StarterTone, "self" | "owner" | "automation"> {
  return PERSON_TONES[hashString(normalizedIdentity) % PERSON_TONES.length];
}

function formatToken(token: string): string {
  if (!token) return "";
  // Preserve intentional mixed case (e.g. "McDonald"), normalize all-lower or all-upper tokens
  if (token === token.toLowerCase() || token === token.toUpperCase()) {
    return token.charAt(0).toUpperCase() + token.slice(1).toLowerCase();
  }
  return token;
}

function extractNameTokens(raw: string): string[] {
  let base = raw.trim();
  if (!base) return [];
  const atIdx = base.indexOf("@");
  if (atIdx > 0) {
    base = base.slice(0, atIdx);
  } else if (atIdx === 0) {
    base = base.slice(1);
  }
  const plusIdx = base.indexOf("+");
  if (plusIdx > 0) {
    base = base.slice(0, plusIdx);
  }
  return base
    .split(/[._\-\s]+/)
    .map((part) => part.trim())
    .filter(Boolean)
    .map(formatToken);
}

function buildInitials(tokens: string[]): string {
  if (tokens.length >= 2) {
    const first = tokens[0].charAt(0);
    const last = tokens[tokens.length - 1].charAt(0);
    return (first + last).toUpperCase();
  }
  if (tokens.length === 1 && tokens[0].length > 0) {
    return tokens[0].charAt(0).toUpperCase();
  }
  return "?";
}

function abbreviateName(tokens: string[]): string {
  if (tokens.length >= 2) {
    return `${tokens[0]} ${tokens[tokens.length - 1].charAt(0)}.`;
  }
  return tokens[0] || "";
}

/**
 * Normalize a task's `created_by` string into consistent, readable attribution
 * metadata relative to the currently authenticated `currentActor`.
 */
export function formatStarter(
  createdBy?: string | null,
  currentActor?: string | null
): StarterInfo {
  const raw = (createdBy ?? "").trim();
  const actor = (currentActor ?? "").trim();
  const rawLower = raw.toLowerCase();
  const actorLower = actor.toLowerCase();

  // Automated release / system starters
  if (rawLower === "swarm-release" || rawLower === "swarm_release") {
    return {
      kind: "automation",
      label: "Release",
      shortLabel: "Release",
      detailLabel: "Automated release",
      initials: "",
      tooltip: `Started automatically by Swarm Release (${raw})`,
      raw,
      tone: "automation",
      isCurrentUser: false,
    };
  }
  if (rawLower.startsWith("swarm-") || rawLower.startsWith("swarm_")) {
    const suffixTokens = extractNameTokens(raw.slice(6));
    const suffixLabel = suffixTokens.join(" ") || "Automation";
    return {
      kind: "automation",
      label: suffixLabel,
      shortLabel: suffixLabel,
      detailLabel: `Automated ${suffixLabel.toLowerCase()}`,
      initials: "",
      tooltip: `Started automatically by Swarm (${raw})`,
      raw,
      tone: "automation",
      isCurrentUser: false,
    };
  }

  // Older or local sprints without a named Tailscale account
  if (!rawLower || rawLower === "owner") {
    const actorIsLocal = !actorLower || actorLower === "owner";
    if (actorIsLocal) {
      return {
        kind: "self",
        label: "You",
        shortLabel: "You",
        detailLabel: "You",
        initials: "Y",
        tooltip: rawLower === "owner" ? "Started by you (local owner)" : "Started by you (local)",
        raw: raw || "owner",
        tone: "self",
        isCurrentUser: true,
      };
    }
    return {
      kind: "owner",
      label: "Owner",
      shortLabel: "Owner",
      detailLabel: "Owner",
      initials: "O",
      tooltip: "Started by workspace owner (local)",
      raw: raw || "owner",
      tone: "owner",
      isCurrentUser: false,
    };
  }

  // Named human starter
  const tokens = extractNameTokens(raw);
  const fullName = tokens.join(" ") || raw;
  const initials = buildInitials(tokens);
  const shortLabel = abbreviateName(tokens) || fullName;
  const label = tokens.length >= 2 && fullName.length > 18 ? shortLabel : fullName;
  const isSelf = Boolean(actorLower) && rawLower === actorLower;

  if (isSelf) {
    return {
      kind: "self",
      label: "You",
      shortLabel: "You",
      detailLabel: "You",
      initials,
      tooltip:
        raw.toLowerCase() !== fullName.toLowerCase()
          ? `Started by you (${raw})`
          : `Started by you (${fullName})`,
      raw,
      tone: "self",
      isCurrentUser: true,
    };
  }

  const tooltip =
    raw.toLowerCase() !== fullName.toLowerCase()
      ? `Started by ${fullName} (${raw})`
      : `Started by ${fullName}`;

  return {
    kind: "person",
    label,
    shortLabel,
    detailLabel: fullName,
    initials,
    tooltip,
    raw,
    tone: pickPersonTone(rawLower),
    isCurrentUser: false,
  };
}

/**
 * Returns true when a user search query matches a sprint's starter label or identity.
 */
export function matchesStarterSearch(
  query: string,
  createdBy?: string | null,
  currentActor?: string | null
): boolean {
  const needle = query.trim().toLowerCase();
  if (!needle) return true;
  const info = formatStarter(createdBy, currentActor);
  return (
    info.label.toLowerCase().includes(needle) ||
    info.shortLabel.toLowerCase().includes(needle) ||
    info.detailLabel.toLowerCase().includes(needle) ||
    info.raw.toLowerCase().includes(needle) ||
    (info.kind === "automation" && "automated release".includes(needle))
  );
}
