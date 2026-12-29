import { useRef, useState } from "react";
import { Check, HelpCircle, Loader2, Send } from "lucide-react";
import { timeAgo } from "./StatusBadge";
import type { Question } from "../types";

interface Props {
  questions: Question[];
  inlineAnswers: Record<string, string>;
  onChangeAnswer: (questionId: string, value: string) => void;
  onAnswer: (question: Question, answer: string) => Promise<void> | void;
  onAnswerBatch?: (taskId: string, answers: Record<string, string>) => Promise<void>;
  onOpenTask: (taskId: string) => void;
}

interface TaskQuestionGroup {
  taskId: string;
  taskTitle: string;
  projectName: string;
  questions: Question[];
}

const NEEDS_INPUT_STATUS = "needs_input";

export function OpenQuestionsStrip({
  questions,
  inlineAnswers,
  onChangeAnswer,
  onAnswer,
  onAnswerBatch,
  onOpenTask,
}: Props) {
  const [submittingKeys, setSubmittingKeys] = useState<Record<string, boolean>>({});
  const [stripError, setStripError] = useState("");
  const submittingRef = useRef<Set<string>>(new Set());
  const inputRefs = useRef<Record<string, HTMLInputElement | null>>({});
  const submitBtnRefs = useRef<Record<string, HTMLButtonElement | null>>({});

  const visibleQuestions = questions.filter(
    (q) =>
      !q.answer &&
      !q.task_archived &&
      q.task_status === NEEDS_INPUT_STATUS
  );

  if (visibleQuestions.length === 0) return null;

  // Group open questions by task so multi-question tasks let users select all answers before submitting.
  const groups: TaskQuestionGroup[] = [];
  const byTask = new Map<string, TaskQuestionGroup>();
  for (const q of visibleQuestions) {
    let g = byTask.get(q.task_id);
    if (!g) {
      g = {
        taskId: q.task_id,
        taskTitle: q.task_title || q.task_id,
        projectName: q.project_name || "",
        questions: [],
      };
      byTask.set(q.task_id, g);
      groups.push(g);
    }
    g.questions.push(q);
  }

  async function submitSingle(q: Question, rawAnswer: string) {
    const answer = (rawAnswer || "").trim();
    if (!answer) return;
    if (submittingRef.current.has(q.id) || submittingRef.current.has(q.task_id)) return;
    submittingRef.current.add(q.id);
    setSubmittingKeys((prev) => ({ ...prev, [q.id]: true }));
    setStripError("");
    try {
      await onAnswer(q, answer);
    } catch (e: unknown) {
      setStripError(e instanceof Error ? e.message : "Failed to submit answer");
    } finally {
      submittingRef.current.delete(q.id);
      setSubmittingKeys((prev) => {
        const next = { ...prev };
        delete next[q.id];
        return next;
      });
    }
  }

  async function submitBatch(group: TaskQuestionGroup) {
    if (submittingRef.current.has(group.taskId)) return;
    const payload: Record<string, string> = {};
    for (const q of group.questions) {
      const val = (inlineAnswers[q.id] || q.recommended || "").trim();
      if (!val) return;
      payload[q.id] = val;
    }
    if (Object.keys(payload).length !== group.questions.length) return;
    submittingRef.current.add(group.taskId);
    setSubmittingKeys((prev) => ({ ...prev, [group.taskId]: true }));
    setStripError("");
    try {
      if (onAnswerBatch) {
        await onAnswerBatch(group.taskId, payload);
      } else {
        for (const q of group.questions) {
          if (payload[q.id]) {
            await onAnswer(q, payload[q.id]);
          }
        }
      }
    } catch (e: unknown) {
      setStripError(e instanceof Error ? e.message : "Failed to submit answers");
    } finally {
      submittingRef.current.delete(group.taskId);
      setSubmittingKeys((prev) => {
        const next = { ...prev };
        delete next[group.taskId];
        return next;
      });
    }
  }

  const hasMultiTask = groups.some((g) => g.questions.length > 1);

  return (
    <div className="rounded-xl border border-amber-500/35 bg-amber-500/[0.04] p-4 space-y-3">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2 text-xs font-semibold text-amber-300 uppercase tracking-wider">
          <HelpCircle className="w-3.5 h-3.5" />
          Waiting on your answer ({visibleQuestions.length})
        </div>
        <span className="text-[11px] text-zinc-500">
          {hasMultiTask ? "Select options and submit" : "Click an option to reply immediately"}
        </span>
      </div>
      {stripError && (
        <div className="rounded-lg border border-rose-500/35 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
          {stripError}
        </div>
      )}
      <div className="space-y-3">
        {groups.map((group) => {
          const isMulti = group.questions.length > 1;
          const groupBusy = Boolean(submittingKeys[group.taskId]);
          const canSubmitBatch = group.questions.every((q) => Boolean((inlineAnswers[q.id] || q.recommended || "").trim()));

          return (
            <div
              key={group.taskId}
              className={isMulti ? "rounded-lg border border-amber-500/20 bg-zinc-950/40 p-3 space-y-2.5" : "space-y-2.5"}
            >
              {isMulti && (
                <div className="flex items-center justify-between gap-2 text-xs px-0.5">
                  <button
                    type="button"
                    onClick={() => onOpenTask(group.taskId)}
                    className="font-medium text-zinc-300 hover:text-zinc-100 truncate"
                  >
                    {group.projectName ? `${group.projectName} · ` : ""}
                    {group.taskTitle} ({group.questions.length} questions)
                  </button>
                  <span className="text-[11px] text-zinc-500 shrink-0">Pick all answers, then submit</span>
                </div>
              )}

              {group.questions.map((q) => {
                const qBusy = groupBusy || Boolean(submittingKeys[q.id]);
                const currentVal = inlineAnswers[q.id] || "";

                return (
                  <div key={q.id} className="rounded-lg border border-zinc-800/90 bg-[#111114] p-3.5 space-y-2.5">
                    {!isMulti && (
                      <div className="flex items-center justify-between gap-2 text-xs">
                        <button
                          type="button"
                          onClick={() => onOpenTask(q.task_id)}
                          className="font-medium text-zinc-400 hover:text-zinc-200 truncate"
                        >
                          {q.project_name} · {q.task_title}
                        </button>
                        <span className="text-zinc-500 shrink-0">{timeAgo(q.created_at)}</span>
                      </div>
                    )}
                    <div className="space-y-1">
                      <p className="text-sm font-medium text-zinc-100 leading-snug">{q.prompt}</p>
                      {q.why && <p className="text-xs text-zinc-400 leading-relaxed">{q.why}</p>}
                    </div>
                    {q.options.length > 0 && (
                      <div className="flex flex-wrap gap-2">
                        {q.options.map((opt) => {
                          const isRec = opt === q.recommended;
                          const isSelected = isMulti && (currentVal || q.recommended) === opt;
                          return (
                            <button
                              key={opt}
                              type="button"
                              disabled={qBusy}
                              onClick={() => {
                                if (isMulti) {
                                  onChangeAnswer(q.id, opt);
                                } else {
                                  submitSingle(q, opt);
                                }
                              }}
                              className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-xs transition disabled:opacity-50 disabled:cursor-not-allowed ${
                                isSelected
                                  ? "border-amber-400 bg-amber-400/20 text-amber-100 font-medium"
                                  : isRec
                                  ? "border-amber-400/45 bg-amber-400/10 text-amber-100 hover:bg-amber-400/20 hover:border-amber-400/70 font-medium"
                                  : "border-zinc-700/90 bg-zinc-900/90 text-zinc-200 hover:border-zinc-500 hover:bg-zinc-800"
                              }`}
                            >
                              {isSelected && <Check className="w-3 h-3 text-amber-300" />}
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
                        ref={(el) => {
                          inputRefs.current[q.id] = el;
                        }}
                        value={currentVal}
                        disabled={qBusy}
                        onChange={(e) => onChangeAnswer(q.id, e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter") {
                            if (isMulti) {
                              e.preventDefault();
                              if (e.metaKey || e.ctrlKey) {
                                if (canSubmitBatch) submitBatch(group);
                                return;
                              }
                              const qIdx = group.questions.findIndex((item) => item.id === q.id);
                              const remaining = [
                                ...group.questions.slice(qIdx + 1),
                                ...group.questions.slice(0, qIdx),
                              ];
                              const nextUnanswered = remaining.find(
                                (item) => !(inlineAnswers[item.id] || item.recommended || "").trim()
                              );
                              const nextTarget = nextUnanswered || group.questions[qIdx + 1];
                              if (nextTarget && inputRefs.current[nextTarget.id]) {
                                inputRefs.current[nextTarget.id]?.focus();
                              } else {
                                submitBtnRefs.current[group.taskId]?.focus();
                              }
                            } else {
                              submitSingle(q, currentVal || q.recommended || "");
                            }
                          }
                        }}
                        placeholder={
                          isMulti
                            ? "Or type a custom answer… (⌘Enter to submit all)"
                            : "Or type a custom answer..."
                        }
                        className="flex-1 rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-1.5 text-xs text-zinc-100 placeholder-zinc-600 focus:outline-none focus:border-amber-400 disabled:opacity-50"
                      />
                      {!isMulti && (
                        <button
                          type="button"
                          onClick={() => submitSingle(q, currentVal || q.recommended || "")}
                          disabled={qBusy || (!currentVal.trim() && !q.recommended)}
                          className="inline-flex items-center gap-1.5 rounded-lg bg-amber-400 px-3 py-1.5 text-xs font-semibold text-zinc-950 hover:bg-amber-300 disabled:opacity-40 disabled:cursor-not-allowed"
                        >
                          {qBusy ? <Loader2 className="w-3 h-3 animate-spin" /> : null}
                          Reply
                        </button>
                      )}
                    </div>
                  </div>
                );
              })}

              {isMulti && (
                <div className="flex justify-end pt-0.5">
                  <button
                    ref={(el) => {
                      submitBtnRefs.current[group.taskId] = el;
                    }}
                    type="button"
                    onClick={() => submitBatch(group)}
                    disabled={groupBusy || !canSubmitBatch}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-amber-400 px-3.5 py-1.5 text-xs font-semibold text-zinc-950 hover:bg-amber-300 disabled:opacity-40 disabled:cursor-not-allowed"
                  >
                    {groupBusy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Send className="w-3.5 h-3.5" />}
                    Submit &amp; Continue
                  </button>
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
