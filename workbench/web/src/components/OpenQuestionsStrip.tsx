import { HelpCircle } from "lucide-react";
import { timeAgo } from "./StatusBadge";
import type { Question } from "../types";

interface Props {
  questions: Question[];
  inlineAnswers: Record<string, string>;
  onChangeAnswer: (questionId: string, value: string) => void;
  onAnswer: (question: Question, answer: string) => void;
  onOpenTask: (taskId: string) => void;
}

export function OpenQuestionsStrip({
  questions,
  inlineAnswers,
  onChangeAnswer,
  onAnswer,
  onOpenTask,
}: Props) {
  if (questions.length === 0) return null;

  return (
    <div className="rounded-xl border border-amber-500/35 bg-amber-500/[0.04] p-4 space-y-3">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2 text-xs font-semibold text-amber-300 uppercase tracking-wider">
          <HelpCircle className="w-3.5 h-3.5" />
          Waiting on your answer ({questions.length})
        </div>
        <span className="text-[11px] text-zinc-500">Click an option to reply immediately</span>
      </div>
      <div className="space-y-2.5">
        {questions.map((q) => (
          <div key={q.id} className="rounded-lg border border-zinc-800/90 bg-[#111114] p-3.5 space-y-2.5">
            <div className="flex items-center justify-between gap-2 text-xs">
              <button
                onClick={() => onOpenTask(q.task_id)}
                className="font-medium text-zinc-400 hover:text-zinc-200 truncate"
              >
                {q.project_name} · {q.task_title}
              </button>
              <span className="text-zinc-500 shrink-0">{timeAgo(q.created_at)}</span>
            </div>
            <div className="space-y-1">
              <p className="text-sm font-medium text-zinc-100 leading-snug">{q.prompt}</p>
              {q.why && <p className="text-xs text-zinc-400 leading-relaxed">{q.why}</p>}
            </div>
            {q.options.length > 0 && (
              <div className="flex flex-wrap gap-2">
                {q.options.map((opt) => {
                  const isRec = opt === q.recommended;
                  return (
                    <button
                      key={opt}
                      onClick={() => onAnswer(q, opt)}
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
                onChange={(e) => onChangeAnswer(q.id, e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") onAnswer(q, inlineAnswers[q.id] || "");
                }}
                placeholder="Or type a custom answer..."
                className="flex-1 rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-1.5 text-xs text-zinc-100 placeholder-zinc-600 focus:outline-none focus:border-amber-400"
              />
              <button
                onClick={() => onAnswer(q, inlineAnswers[q.id] || q.recommended || "")}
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
  );
}
