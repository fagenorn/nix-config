import type { DiffInfo } from "../types";

interface Props {
  diff: DiffInfo | null;
}

export function TaskDiffTab({ diff }: Props) {
  if (!diff || diff.files.length === 0) {
    return (
      <div className="space-y-4">
        <div className="rounded-xl border border-zinc-800 bg-zinc-950/50 p-8 text-center text-sm text-zinc-500">
          No file changes recorded yet.
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {diff.commits.length > 0 && (
        <div className="rounded-xl border border-zinc-800 bg-zinc-950/60 p-3.5 space-y-1.5">
          <div className="text-[11px] uppercase tracking-wider text-zinc-500 font-semibold">Checkpoints</div>
          {diff.commits.map((c) => (
            <div key={c.sha} className="flex items-center justify-between text-xs gap-2">
              <div className="flex items-center gap-2 min-w-0">
                <span className="font-mono text-emerald-400">{c.sha}</span>
                <span className="text-zinc-200 truncate">{c.subject}</span>
              </div>
              <span className="text-zinc-500 shrink-0">{c.when}</span>
            </div>
          ))}
        </div>
      )}

      <div className="rounded-xl border border-zinc-800 bg-zinc-950/60 p-3.5 space-y-1">
        <div className="text-[11px] uppercase tracking-wider text-zinc-500 font-semibold mb-1.5">
          Changed Files ({diff.files.length})
        </div>
        {diff.files.map((f) => (
          <div key={f.path} className="flex items-center justify-between text-xs font-mono py-0.5">
            <span className="text-zinc-300 truncate">{f.path}</span>
            <span className="shrink-0 ml-3">
              <span className="text-emerald-400">+{f.additions}</span>{" "}
              <span className="text-rose-400">-{f.deletions}</span>
            </span>
          </div>
        ))}
      </div>

      <div className="rounded-xl border border-zinc-800 bg-[#0b0b0e] overflow-x-auto font-mono text-xs leading-5 p-3">
        {diff.diff.split("\n").map((line, i) => {
          let cls = "text-zinc-400";
          if (line.startsWith("+") && !line.startsWith("+++")) cls = "text-emerald-300 bg-emerald-500/10";
          else if (line.startsWith("-") && !line.startsWith("---")) cls = "text-rose-300 bg-rose-500/10";
          else if (line.startsWith("@@")) cls = "text-sky-300 bg-sky-500/10";
          else if (line.startsWith("diff --git")) cls = "text-zinc-100 font-semibold pt-2 border-t border-zinc-800 mt-2";
          return (
            <div key={i} className={`px-2 whitespace-pre ${cls}`}>
              {line || " "}
            </div>
          );
        })}
      </div>
    </div>
  );
}
