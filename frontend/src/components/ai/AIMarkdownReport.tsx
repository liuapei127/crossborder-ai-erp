import { Fragment, type ReactNode } from "react";
import { Badge, type BadgeTone } from "@/components/ui/primitives";

type Block =
  | { type: "heading"; level: number; text: string }
  | { type: "table"; headers: string[]; rows: string[][] }
  | { type: "ul"; items: string[] }
  | { type: "ol"; items: string[] }
  | { type: "quote"; lines: string[] }
  | { type: "hr" }
  | { type: "paragraph"; lines: string[] };

function isTableSeparator(line: string): boolean {
  const trimmed = line.trim();
  if (!trimmed.includes("|") || !trimmed.includes("-")) return false;
  const cells = trimmed
    .replace(/^\|/, "")
    .replace(/\|$/, "")
    .split("|")
    .map((c) => c.trim());
  return cells.length > 0 && cells.every((c) => /^:?-{2,}:?$/.test(c));
}

function splitTableRow(line: string): string[] {
  const source = line.trim().replace(/^\|/, "").replace(/\|$/, "");
  const cells: string[] = [];
  let cell = "";
  let escaped = false;
  for (const char of source) {
    if (escaped) {
      cell += char;
      escaped = false;
    } else if (char === "\\") {
      escaped = true;
    } else if (char === "|") {
      cells.push(cell.trim());
      cell = "";
    } else {
      cell += char;
    }
  }
  if (escaped) cell += "\\";
  cells.push(cell.trim());
  return cells;
}

function parseMarkdown(raw: string): Block[] {
  const lines = raw.replace(/\r\n/g, "\n").split("\n");
  const blocks: Block[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    if (!trimmed) {
      i += 1;
      continue;
    }

    // Horizontal rule
    if (/^(-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      blocks.push({ type: "hr" });
      i += 1;
      continue;
    }

    // Heading
    const headingMatch = trimmed.match(/^(#{1,4})\s+(.+)$/);
    if (headingMatch) {
      blocks.push({
        type: "heading",
        level: headingMatch[1].length,
        text: headingMatch[2].trim(),
      });
      i += 1;
      continue;
    }

    // Table (header row + separator row)
    if (trimmed.includes("|") && i + 1 < lines.length && isTableSeparator(lines[i + 1])) {
      const headers = splitTableRow(trimmed);
      i += 2;
      const rows: string[][] = [];
      while (i < lines.length && lines[i].trim().includes("|") && !isTableSeparator(lines[i])) {
        const cols = splitTableRow(lines[i]);
        if (cols.some((c) => c.length > 0)) {
          while (cols.length < headers.length) cols.push("");
          rows.push(cols.slice(0, headers.length));
        }
        i += 1;
      }
      blocks.push({ type: "table", headers, rows });
      continue;
    }

    // Blockquote
    if (trimmed.startsWith(">")) {
      const qLines: string[] = [];
      while (i < lines.length && lines[i].trim().startsWith(">")) {
        qLines.push(lines[i].trim().replace(/^>\s?/, ""));
        i += 1;
      }
      blocks.push({ type: "quote", lines: qLines });
      continue;
    }

    // Unordered list
    if (/^[-*•]\s+/.test(trimmed)) {
      const items: string[] = [];
      while (i < lines.length && /^[-*•]\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^[-*•]\s+/, ""));
        i += 1;
      }
      blocks.push({ type: "ul", items });
      continue;
    }

    // Ordered list
    if (/^\d+\.\s+/.test(trimmed)) {
      const items: string[] = [];
      while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^\d+\.\s+/, ""));
        i += 1;
      }
      blocks.push({ type: "ol", items });
      continue;
    }

    // Paragraph (stop before structural blocks)
    const pLines: string[] = [];
    while (i < lines.length) {
      const cur = lines[i].trim();
      if (
        !cur ||
        /^(-{3,}|\*{3,}|_{3,})$/.test(cur) ||
        /^#{1,4}\s+/.test(cur) ||
        cur.startsWith(">") ||
        /^[-*•]\s+/.test(cur) ||
        /^\d+\.\s+/.test(cur) ||
        (cur.includes("|") && i + 1 < lines.length && isTableSeparator(lines[i + 1]))
      ) {
        break;
      }
      pLines.push(cur);
      i += 1;
    }
    if (pLines.length > 0) {
      blocks.push({ type: "paragraph", lines: pLines });
    }
  }

  return blocks;
}

function renderInline(text: string): ReactNode {
  const tokenRegex = /(\*\*[^*]+\*\*|`[^`]+`|【演示数据】)/g;
  const parts = text.split(tokenRegex);
  return parts.map((part, idx) => {
    if (!part) return null;
    if (part === "【演示数据】") {
      return (
        <Badge key={idx} tone="amber" className="mr-1.5 align-middle text-[11px]">
          演示数据
        </Badge>
      );
    }
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
      return (
        <strong key={idx} className="font-semibold text-slate-900">
          {part.slice(2, -2)}
        </strong>
      );
    }
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
      return (
        <code
          key={idx}
          className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[11.5px] text-slate-800"
        >
          {part.slice(1, -1)}
        </code>
      );
    }
    return <Fragment key={idx}>{part}</Fragment>;
  });
}

function detectCellBadge(raw: string): { label: string; tone: BadgeTone } | null {
  const clean = raw.replace(/\*\*/g, "").trim();
  if (!clean) return { label: "留空", tone: "slate" };
  if (/^\[?留空\]?$/.test(clean) || clean === "缺失" || clean === "❌ 缺失" || clean === "[缺失]") {
    return { label: "缺失 / 留空", tone: "rose" };
  }
  if (clean.includes("已脱敏") || clean.includes("无成本查看权")) {
    return { label: clean.replace(/^[⚠️🔒\s]+/, ""), tone: "slate" };
  }
  if (/^[✅✓]\s*已核验$/.test(clean) || clean === "已核验" || clean === "正常" || clean === "健康") {
    return { label: clean.replace(/^[✅✓\s]+/, ""), tone: "emerald" };
  }
  if (/^[⚠️]\s*待补齐$/.test(clean) || clean === "待补齐" || clean === "待核验" || clean === "需关注") {
    return { label: clean.replace(/^[⚠️\s]+/, ""), tone: "amber" };
  }
  if (/^[❌✖]\s*缺失/.test(clean) || clean === "高风险") {
    return { label: clean.replace(/^[❌✖\s]+/, ""), tone: "rose" };
  }
  return null;
}

export function AIMarkdownReport({ content }: { content: string }) {
  const blocks = parseMarkdown(content);

  return (
    <div className="space-y-3.5 text-[13.5px] leading-relaxed text-slate-700">
      {blocks.map((block, idx) => {
        if (block.type === "hr") {
          return <hr key={idx} className="my-3 border-slate-200/80" />;
        }

        if (block.type === "heading") {
          if (block.level === 1) {
            return (
              <h3
                key={idx}
                className="border-b border-slate-200/90 pb-2 text-[15px] font-semibold tracking-tight text-slate-900"
              >
                {renderInline(block.text)}
              </h3>
            );
          }
          if (block.level === 2) {
            return (
              <div key={idx} className="flex items-center gap-2 pt-2">
                <span className="h-3.5 w-1 rounded-full bg-slate-800" />
                <h4 className="text-[13.5px] font-semibold text-slate-900">
                  {renderInline(block.text)}
                </h4>
              </div>
            );
          }
          return (
            <h5 key={idx} className="pt-1 text-xs font-semibold tracking-wide text-slate-800">
              {renderInline(block.text)}
            </h5>
          );
        }

        if (block.type === "table") {
          return (
            <div
              key={idx}
              className="overflow-x-auto rounded-lg border border-slate-200/90 bg-white"
            >
              <table className="w-full border-collapse text-left text-xs">
                <thead>
                  <tr className="border-b border-slate-200 bg-slate-50/90 text-slate-600">
                    {block.headers.map((h, hIdx) => (
                      <th key={hIdx} className="whitespace-nowrap px-3.5 py-2.5 font-semibold">
                        {renderInline(h)}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {block.rows.map((row, rIdx) => (
                    <tr
                      key={rIdx}
                      className={rIdx % 2 === 1 ? "bg-slate-50/40 hover:bg-slate-50" : "hover:bg-slate-50/70"}
                    >
                      {row.map((cell, cIdx) => {
                        const pill = cIdx > 0 ? detectCellBadge(cell) : null;
                        return (
                          <td
                            key={cIdx}
                            className={`px-3.5 py-2 align-top tabular-nums ${
                              cIdx === 0 ? "whitespace-nowrap font-medium text-slate-800" : "text-slate-700"
                            }`}
                          >
                            {pill ? <Badge tone={pill.tone}>{pill.label}</Badge> : renderInline(cell)}
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          );
        }

        if (block.type === "quote") {
          return (
            <div
              key={idx}
              className="rounded-r-lg border-l-3 border-slate-300 bg-slate-50/80 px-3.5 py-2.5 text-xs text-slate-600"
            >
              {block.lines.map((l, lIdx) => (
                <p key={lIdx}>{renderInline(l)}</p>
              ))}
            </div>
          );
        }

        if (block.type === "ul") {
          return (
            <ul key={idx} className="space-y-1.5 pl-1">
              {block.items.map((item, itemIdx) => (
                <li key={itemIdx} className="flex items-start gap-2">
                  <span className="mt-2 h-1.5 w-1.5 shrink-0 rounded-full bg-slate-400" />
                  <span className="min-w-0 flex-1">{renderInline(item)}</span>
                </li>
              ))}
            </ul>
          );
        }

        if (block.type === "ol") {
          return (
            <ol key={idx} className="space-y-1.5 pl-0.5">
              {block.items.map((item, itemIdx) => (
                <li key={itemIdx} className="flex items-start gap-2.5">
                  <span className="mt-0.5 inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-slate-100 text-[11px] font-semibold tabular-nums text-slate-700">
                    {itemIdx + 1}
                  </span>
                  <span className="min-w-0 flex-1">{renderInline(item)}</span>
                </li>
              ))}
            </ol>
          );
        }

        // Paragraph (detect standalone italic note lines like *注：...*)
        const joined = block.lines.join(" ");
        if (joined.startsWith("*") && joined.endsWith("*") && !joined.startsWith("**") && joined.length > 4) {
          return (
            <div
              key={idx}
              className="rounded-md border border-slate-200/80 bg-slate-50/70 px-3 py-2 text-xs text-slate-600"
            >
              {renderInline(joined.slice(1, -1))}
            </div>
          );
        }

        return (
          <div key={idx} className="space-y-1">
            {block.lines.map((l, lIdx) => (
              <p key={lIdx}>{renderInline(l)}</p>
            ))}
          </div>
        );
      })}
    </div>
  );
}
