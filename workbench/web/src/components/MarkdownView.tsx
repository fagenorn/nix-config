import { memo, type ReactNode } from "react";

/**
 * Lightweight, dependency-free Markdown renderer for assistant summaries and plans.
 * Renders headings, bullet/numbered lists, bold, inline code, links, and fenced code blocks cleanly.
 */
function renderInline(text: string): ReactNode[] {
  const out: ReactNode[] = [];
  // Match http(s) links, local file:// links, inline code, or bold text
  const tokenRe = /(\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)|\[([^\]]+)\]\(file:\/\/[^\s)]+\)|`([^`]+)`|\*\*([^*]+)\*\*)/g;
  let last = 0;
  let key = 0;
  let match: RegExpExecArray | null;

  while ((match = tokenRe.exec(text)) !== null) {
    if (match.index > last) {
      out.push(text.slice(last, match.index));
    }
    if (match[2] && match[3]) {
      out.push(
        <a
          key={key++}
          href={match[3]}
          target="_blank"
          rel="noreferrer"
          className="text-zinc-100 underline decoration-zinc-600 underline-offset-2 hover:decoration-zinc-300"
        >
          {match[2]}
        </a>
      );
    } else if (match[4] !== undefined) {
      out.push(
        <code
          key={key++}
          className="rounded bg-zinc-800/80 px-1.5 py-0.5 font-mono text-[11px] text-zinc-300"
        >
          {match[4]}
        </code>
      );
    } else if (match[5] !== undefined) {
      out.push(
        <code
          key={key++}
          className="rounded bg-zinc-800/90 px-1.5 py-0.5 font-mono text-[12px] text-zinc-200"
        >
          {match[5]}
        </code>
      );
    } else if (match[6] !== undefined) {
      out.push(
        <strong key={key++} className="font-semibold text-zinc-100">
          {match[6]}
        </strong>
      );
    }
    last = match.index + match[0].length;
  }
  if (last < text.length) {
    out.push(text.slice(last));
  }
  return out;
}

export const MarkdownView = memo(function MarkdownView({
  content,
  className = "",
}: {
  content: string;
  className?: string;
}) {
  // Strip internal control blocks (`needs_input` / `post_merge` / `learning` / `summary`) from visual prose
  const clean = (content || "")
    .replace(/```(?:needs_input|post_merge|learning|summary)\s*\{[\s\S]*?\}\s*```/g, "")
    .trim();

  if (!clean) return null;

  const lines = clean.split("\n");
  const blocks: ReactNode[] = [];
  let i = 0;
  let k = 0;

  while (i < lines.length) {
    const line = lines[i];

    // Fenced code block
    if (line.trim().startsWith("```")) {
      const codeLines: string[] = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith("```")) {
        codeLines.push(lines[i]);
        i++;
      }
      i++; // skip closing fence
      blocks.push(
        <pre
          key={k++}
          className="rounded-lg border border-zinc-800/80 bg-[#0b0b0e] p-3 font-mono text-xs text-zinc-300 overflow-x-auto leading-relaxed"
        >
          <code>{codeLines.join("\n")}</code>
        </pre>
      );
      continue;
    }

    // Blank line
    if (!line.trim()) {
      i++;
      continue;
    }

    // Headings
    const hMatch = line.match(/^(#{1,4})\s+(.+)$/);
    if (hMatch) {
      const level = hMatch[1].length;
      const cls =
        level <= 2
          ? "text-sm font-semibold text-zinc-100 pt-1"
          : "text-[13px] font-semibold text-zinc-200 pt-0.5";
      blocks.push(
        <div key={k++} className={cls}>
          {renderInline(hMatch[2])}
        </div>
      );
      i++;
      continue;
    }

    // Markdown table (header row + separator row + optional body rows)
    const isTableSep = (s: string) => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$/.test(s);
    const parseCells = (s: string) =>
      s
        .trim()
        .replace(/^\|/, "")
        .replace(/\|$/, "")
        .split("|")
        .map((c) => c.trim());

    if (line.includes("|") && i + 1 < lines.length && isTableSep(lines[i + 1])) {
      const headers = parseCells(line);
      i += 2; // skip header & separator
      const rows: string[][] = [];
      while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
        rows.push(parseCells(lines[i]));
        i++;
      }
      blocks.push(
        <div key={k++} className="overflow-x-auto rounded-lg border border-zinc-800/90 bg-[#0b0b0e]">
          <table className="w-full text-left border-collapse text-xs">
            <thead>
              <tr className="border-b border-zinc-800 bg-zinc-900/70 text-zinc-300">
                {headers.map((h, idx) => (
                  <th key={idx} className="px-3 py-2 font-medium whitespace-nowrap">
                    {renderInline(h)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/60 text-zinc-200 tabular-nums">
              {rows.map((r, rIdx) => (
                <tr key={rIdx} className="hover:bg-zinc-900/40">
                  {headers.map((_, cIdx) => (
                    <td key={cIdx} className="px-3 py-2 align-top leading-relaxed">
                      {renderInline(r[cIdx] || "")}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
      continue;
    }

    // Bullet list
    if (/^\s*[-*]\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*[-*]\s+/, ""));
        i++;
      }
      blocks.push(
        <ul key={k++} className="space-y-1.5 pl-4 list-disc marker:text-zinc-600">
          {items.map((it, idx) => (
            <li key={idx} className="text-[13px] text-zinc-300 leading-relaxed">
              {renderInline(it)}
            </li>
          ))}
        </ul>
      );
      continue;
    }

    // Numbered list
    if (/^\s*\d+\.\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*\d+\.\s+/, ""));
        i++;
      }
      blocks.push(
        <ol key={k++} className="space-y-1.5 pl-4 list-decimal marker:text-zinc-500">
          {items.map((it, idx) => (
            <li key={idx} className="text-[13px] text-zinc-300 leading-relaxed">
              {renderInline(it)}
            </li>
          ))}
        </ol>
      );
      continue;
    }

    // Regular paragraph (combine adjacent prose lines)
    const para: string[] = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !lines[i].trim().startsWith("```") &&
      !/^#{1,4}\s+/.test(lines[i]) &&
      !/^\s*[-*]\s+/.test(lines[i]) &&
      !/^\s*\d+\.\s+/.test(lines[i]) &&
      !(lines[i].includes("|") && i + 1 < lines.length && isTableSep(lines[i + 1]))
    ) {
      para.push(lines[i]);
      i++;
    }
    blocks.push(
      <p key={k++} className="text-[13px] text-zinc-200 leading-relaxed">
        {renderInline(para.join(" "))}
      </p>
    );
  }

  return <div className={`space-y-2.5 ${className}`}>{blocks}</div>;
});
