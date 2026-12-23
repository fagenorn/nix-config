import { Check, Loader2, Send, Sparkles } from "lucide-react";
import { MarkdownView } from "./MarkdownView";
import type { StructuredPlan, Task } from "../types";

interface Props {
  task: Task;
  structuredPlan: StructuredPlan | null;
  showApprovalBar: boolean;
  isRevisingPlan: boolean;
  busy: string;
  planTweak: string;
  onPlanTweakChange: (value: string) => void;
  onApprove: () => void;
  onSendPlanTweak: () => void;
}

export function ProposedPlanCard({
  task,
  structuredPlan,
  showApprovalBar,
  isRevisingPlan,
  busy,
  planTweak,
  onPlanTweakChange,
  onApprove,
  onSendPlanTweak,
}: Props) {
  return (
    <div className="rounded-xl border border-zinc-800 bg-[#111114] p-4 sm:p-5 space-y-4">
      <div className="flex items-start justify-between gap-3">
        <div className="space-y-1 min-w-0">
          <div className="inline-flex items-center gap-1.5 text-[11px] font-medium text-zinc-400">
            <Sparkles className="w-3.5 h-3.5 text-amber-400/90" />
            <span>Proposed Plan</span>
          </div>
          {structuredPlan?.summary ? (
            <p className="text-[15px] font-medium text-zinc-100 leading-snug">{structuredPlan.summary}</p>
          ) : (
            <p className="text-[15px] font-medium text-zinc-100 leading-snug">{task.title}</p>
          )}
        </div>
        {isRevisingPlan ? (
          <span className="inline-flex items-center gap-1.5 rounded-full border border-zinc-700 bg-zinc-900 px-2.5 py-1 text-[11px] text-zinc-300 shrink-0">
            <Loader2 className="w-3 h-3 animate-spin text-amber-400" />
            Updating plan…
          </span>
        ) : task.status === "awaiting_approval" ? (
          <span className="inline-flex items-center rounded-full border border-amber-500/30 bg-amber-500/10 px-2.5 py-0.5 text-[11px] font-medium text-amber-300 shrink-0">
            Ready for review
          </span>
        ) : null}
      </div>

      {structuredPlan ? (
        <>
          {structuredPlan.steps.length > 0 && (
            <div className="space-y-2">
              {structuredPlan.steps.map((step, idx) => (
                <div
                  key={`${idx}-${step.title}`}
                  className="flex items-start gap-3 rounded-lg border border-zinc-800/80 bg-[#0b0b0e] px-3.5 py-3"
                >
                  <span className="w-6 h-6 rounded-full border border-zinc-700/80 bg-zinc-900 text-[11px] font-semibold text-zinc-200 flex items-center justify-center shrink-0 mt-0.5 tabular-nums">
                    {idx + 1}
                  </span>
                  <div className="min-w-0 space-y-0.5">
                    <div className="text-[13px] font-semibold text-zinc-100 leading-snug">{step.title}</div>
                    {step.detail && step.detail !== step.title && (
                      <p className="text-xs text-zinc-400 leading-relaxed">{step.detail}</p>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}

          {structuredPlan.impact && (
            <div className="rounded-lg border border-emerald-500/20 bg-emerald-500/[0.06] px-3.5 py-2.5 space-y-0.5">
              <div className="text-[11px] font-medium text-emerald-300/90">What you&apos;ll notice</div>
              <p className="text-xs text-zinc-200 leading-relaxed">{structuredPlan.impact}</p>
            </div>
          )}

          {structuredPlan.risks.length > 0 && (
            <div className="rounded-lg border border-amber-500/20 bg-amber-500/[0.05] px-3.5 py-2.5 space-y-1">
              <div className="text-[11px] font-medium text-amber-300/90">Good to know</div>
              <ul className="space-y-1">
                {structuredPlan.risks.map((risk, idx) => (
                  <li key={idx} className="text-xs text-zinc-300 leading-relaxed flex items-start gap-2">
                    <span className="text-amber-400/80 mt-0.5">•</span>
                    <span>{risk}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </>
      ) : (
        <div className="rounded-lg border border-zinc-800/70 bg-[#0b0b0e] p-3.5">
          <MarkdownView content={task.plan_text} />
        </div>
      )}

      {showApprovalBar && (task.status === "awaiting_approval" || isRevisingPlan) && (
        <div className="pt-3 border-t border-zinc-800/80 space-y-2.5">
          <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2">
            <button
              onClick={onApprove}
              disabled={busy === "approve" || isRevisingPlan}
              className="inline-flex items-center justify-center gap-1.5 rounded-lg bg-zinc-100 px-4 py-2 text-xs font-semibold text-zinc-950 hover:bg-white disabled:opacity-50 transition shrink-0"
            >
              {busy === "approve" ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Check className="w-3.5 h-3.5" />}
              Approve &amp; Start
            </button>
            <div className="flex-1 flex items-center gap-1.5">
              <input
                type="text"
                value={planTweak}
                onChange={(e) => onPlanTweakChange(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.shiftKey) {
                    e.preventDefault();
                    onSendPlanTweak();
                  }
                }}
                disabled={isRevisingPlan || busy === "tweak"}
                placeholder="Tweak this plan..."
                className="flex-1 rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-2 text-xs text-zinc-100 placeholder-zinc-500 focus:outline-none focus:border-zinc-600 disabled:opacity-60"
              />
              <button
                onClick={onSendPlanTweak}
                disabled={!planTweak.trim() || busy === "tweak" || isRevisingPlan}
                className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-2 text-xs font-medium text-zinc-200 hover:bg-zinc-800 disabled:opacity-40 transition shrink-0"
              >
                {busy === "tweak" || isRevisingPlan ? (
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                ) : (
                  <Send className="w-3.5 h-3.5" />
                )}
                Update
              </button>
            </div>
          </div>
          <p className="text-[11px] text-zinc-500">
            Tweaks update this plan in seconds — nothing is built until you approve.
          </p>
        </div>
      )}
    </div>
  );
}
