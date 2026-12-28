import { Bot } from "lucide-react";
import { formatStarter, type StarterTone } from "./starter";

export type StarterBadgeVariant = "inline" | "compact" | "detail";

interface Props {
  createdBy?: string | null;
  currentActor?: string | null;
  variant?: StarterBadgeVariant;
  className?: string;
}

const AVATAR_TONE_CLASSES: Record<StarterTone, string> = {
  self: "bg-zinc-800/90 text-zinc-200 border-zinc-700/80",
  owner: "bg-zinc-900 text-zinc-400 border-zinc-700/70",
  automation: "bg-sky-500/12 text-sky-300 border-sky-500/25",
  sky: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  violet: "bg-violet-500/15 text-violet-300 border-violet-500/30",
  teal: "bg-teal-500/15 text-teal-300 border-teal-500/30",
  indigo: "bg-indigo-500/15 text-indigo-300 border-indigo-500/30",
  pink: "bg-pink-500/15 text-pink-300 border-pink-500/30",
  cyan: "bg-cyan-500/15 text-cyan-300 border-cyan-500/30",
};

const LABEL_TONE_CLASSES = {
  self: "text-zinc-400",
  owner: "text-zinc-500",
  person: "text-zinc-300",
  automation: "text-sky-300/90",
} as const;

export function StarterBadge({
  createdBy,
  currentActor,
  variant = "inline",
  className = "",
}: Props) {
  const info = formatStarter(createdBy, currentActor);
  const isAutomation = info.kind === "automation";
  const avatarTone = AVATAR_TONE_CLASSES[info.tone];
  const shapeCls = isAutomation ? "rounded-[4px]" : "rounded-full";

  if (variant === "detail") {
    return (
      <span
        data-starter-badge="detail"
        data-starter-kind={info.kind}
        title={info.tooltip}
        aria-label={info.tooltip}
        className={`inline-flex items-center gap-1.5 text-xs ${className}`.trim()}
      >
        <span
          aria-hidden="true"
          className={`inline-flex items-center justify-center w-[18px] h-[18px] border text-[9px] font-semibold leading-none shrink-0 select-none ${shapeCls} ${avatarTone}`}
        >
          {isAutomation ? <Bot className="w-2.5 h-2.5" /> : info.initials}
        </span>
        {isAutomation ? (
          <span className="text-sky-300 font-medium">{info.detailLabel}</span>
        ) : (
          <span className="inline-flex items-center gap-1 min-w-0">
            <span className="text-zinc-500">Started by</span>
            <span className="text-zinc-200 font-medium truncate max-w-[180px]">
              {info.detailLabel}
            </span>
          </span>
        )}
      </span>
    );
  }

  if (variant === "compact") {
    const pillCls = isAutomation
      ? "rounded-md border-sky-500/20 bg-sky-500/[0.06]"
      : "rounded-full border-zinc-800/90 bg-zinc-950/70";
    return (
      <span
        data-starter-badge="compact"
        data-starter-kind={info.kind}
        title={info.tooltip}
        aria-label={info.tooltip}
        className={`inline-flex items-center gap-1.5 border pl-0.5 pr-0.5 sm:pr-2 py-0.5 text-[11px] leading-none shrink-0 ${pillCls} ${className}`.trim()}
      >
        <span
          aria-hidden="true"
          className={`inline-flex items-center justify-center w-4 h-4 border text-[8.5px] font-semibold leading-none shrink-0 select-none ${shapeCls} ${avatarTone}`}
        >
          {isAutomation ? <Bot className="w-2.5 h-2.5" /> : info.initials}
        </span>
        <span className={`hidden sm:inline truncate max-w-[88px] ${LABEL_TONE_CLASSES[info.kind]}`}>
          {info.shortLabel}
        </span>
      </span>
    );
  }

  // Default "inline" variant for sprint list rows
  return (
    <span
      data-starter-badge="inline"
      data-starter-kind={info.kind}
      title={info.tooltip}
      aria-label={info.tooltip}
      className={`inline-flex items-center gap-1.5 min-w-0 max-w-[150px] shrink-0 ${className}`.trim()}
    >
      <span
        aria-hidden="true"
        className={`inline-flex items-center justify-center w-4 h-4 border text-[8.5px] font-semibold leading-none shrink-0 select-none ${shapeCls} ${avatarTone}`}
      >
        {isAutomation ? <Bot className="w-2.5 h-2.5" /> : info.initials}
      </span>
      <span className={`truncate ${LABEL_TONE_CLASSES[info.kind]}`}>{info.label}</span>
    </span>
  );
}
