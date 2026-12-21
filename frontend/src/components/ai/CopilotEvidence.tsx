import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { ArrowUpLeft, BookOpen, ChevronDown, FileSearch, PencilLine, RefreshCw } from "lucide-react";
import { apiFetch, type AIScenarioResponse, type EvidenceItem } from "@/lib/api";
import { CopySummaryButton } from "./AIPanel";
import "./copilot-evidence.css";

type Claim = NonNullable<AIScenarioResponse["claims"]>[number];
type Source = EvidenceItem & { evidence_id: string };
type Joint = { title: string; claims: Claim[]; sources: Map<string, Source> };

// Only the local joint renderer emits these rows. Never turn arbitrary Markdown into controls.
export function jointView(result: AIScenarioResponse): Joint | null {
  if (result.route !== "joint" || !["answered", "partial", "refused"].includes(result.answer_status ?? "")) return null;
  const sources = new Map<string, Source>();
  for (const item of result.evidence) {
    const id = item.evidence_id;
    if (!id || sources.has(id)) return null;
    if (!(item.source_type === "domain_tool" && /^E[1-9]\d*$/.test(id)) &&
        !(item.source_type === "rag_document" && /^K[1-9]\d*$/.test(id))) return null;
    sources.set(id, { ...item, evidence_id: id });
  }
  const [header, ...lines] = result.summary.split("\n");
  const title = header.replace(/^【演示数据】/, "");
  let claims = result.claims;
  if (!claims?.length) {
    // Stage 3 sent the same numbered facts as bullets, without a claims array.
    if (!header.startsWith("【演示数据】") || /\[[EK]\d+\]/.test(header)) return null;
    const end = lines.findIndex(line => !line.startsWith("- "));
    const facts = end < 0 ? lines : lines.slice(0, end);
    claims = [];
    for (const [id, item] of sources) {
      const reference = item.source_type === "rag_document";
      const line = facts.find(row => row.endsWith(`[${id}]`));
      const text = reference ? item.value : line?.slice(2, -(id.length + 2));
      if (!text || typeof text !== "string") return null;
      claims.push({ kind: reference ? "reference" : "fact", text, evidence_ids: [id] });
    }
  }
  const used = new Set<string>();
  for (const claim of claims) {
    if (!Object.hasOwn(groups, claim.kind) || !claim.text || !claim.evidence_ids?.length ||
        new Set(claim.evidence_ids).size !== claim.evidence_ids.length) return null;
    for (const id of claim.evidence_ids) {
      const source = sources.get(id);
      if (!source || (claim.kind === "fact" && source.source_type !== "domain_tool") ||
          (claim.kind === "reference" && source.source_type !== "rag_document")) return null;
      used.add(id);
    }
  }
  if (used.size !== sources.size || (!sources.size && !result.missing_items?.length)) return null;
  return { title, claims, sources };
}

export function QueryActions({ edit, requery }: { edit: () => void; requery?: () => void }) {
  return <>
    <button type="button" onClick={edit}><PencilLine size={14} />补充范围</button>
    {requery && <button type="button" onClick={requery}><RefreshCw size={14} />重新查询</button>}
  </>;
}

function SourceStatus({ item }: { item: Source }) {
  const status = item.document_status;
  return <>
    {status && <span className={/草稿|待核实/.test(status) ? "cp-caution" : "cp-doc-status"}>{status}</span>}
    {item.calculation_note?.includes("检索降级") && <span className="cp-caution">检索降级</span>}
  </>;
}

const documents = "/api/ai/knowledge/documents";
type Catalog = { items: { id: string; active: number; archived: boolean; builtin: boolean; filename: string }[] };
type Detail = { chunks: { id: string; content: string }[] };

async function currentExcerpt({ document_version, source_id, value }: Source, signal: AbortSignal) {
  const [key] = source_id.split("#");
  const match = document_version?.match(/^kb_([a-f0-9]{16})_v([1-9]\d*)_[a-f0-9]{12}$/);
  if (document_version || key.startsWith("kb_")) {
    if (!match || key !== document_version) return null;
  } else if (!key.endsWith(".md")) return null;
  const options = { signal, cache: "no-store" as const };
  const catalog = await apiFetch<Catalog>(documents, options);
  const doc = catalog.items.find(row => !row.archived && (match
    ? row.id === match[1] && row.active === Number(match[2])
    : row.builtin && row.id.startsWith("manual-") && row.filename === key));
  if (!doc) return null;
  const detail = await apiFetch<Detail>(documents + "/" + encodeURIComponent(doc.id), options);
  const text = detail.chunks.find(chunk => chunk.id === source_id)?.content;
  // Built-in manuals lack content hashes. Don't substitute a new paragraph for an older citation.
  if (!text || (!match && !text.replaceAll("**", "").includes(String(value)))) return null;
  return { text, version: doc.active };
}

function Excerpt({ item }: { item: Source }) {
  const managed = !!item.document_version || item.source_id.startsWith("kb_");
  const [content, setContent] = useState<Awaited<ReturnType<typeof currentExcerpt>>>();
  useEffect(() => {
    const controller = new AbortController();
    currentExcerpt(item, controller.signal).catch(() => null).then(value => {
      if (!controller.signal.aborted) setContent(value);
    });
    return () => controller.abort();
  }, [item.source_id, item.document_version, item.value]);
  if (content === undefined) return <p role="status">正在核对文档版本与权限…</p>;
  if (managed && !content) return <p role="status" className="cp-caution">无法核实当前版本或访问权限，请重新查询。</p>;
  return <>
    <p className="cp-source-meta">{item.heading} · {content
      ? "版本 V" + content.version : "内置手册 · 本轮摘录"} · {item.source_id.split("#").at(-1)}</p>
    <blockquote>{content?.text ?? String(item.value ?? "暂无摘录")}</blockquote>
    {managed && <details><summary>完整来源编号</summary>{item.source_id}</details>}
  </>;
}

function Metric({ item }: { item: Source }) {
  const amount = item.value == null || item.value === "" ? "未知" : String(item.value);
  const unit = item.unit || (typeof item.value === "number" ? item.currency : "");
  return <>
    <strong>{amount}{amount !== "未知" && unit ? " " + unit : ""}</strong>
    <p className="cp-source-meta">{[item.scope, item.time_range, item.as_of && item.as_of !== item.time_range
      ? "截至 " + item.as_of : null, item.source_id].filter(Boolean).join(" · ")}</p>
    {item.calculation_note && <p>{item.source_id === "get_shipment_eta_risks" && "预计到仓 "}{item.calculation_note}</p>}
  </>;
}

const groups = { fact: "业务数据", reference: "手册依据与核对步骤", recommendation: "建议" };

export function JointReply({ result, view, edit, requery }: {
  result: AIScenarioResponse; view: Joint; edit: () => void; requery?: () => void;
}) {
  const { title, claims, sources } = view;
  const missing = result.missing_items ?? [];
  const notes = (result.limitations ?? []).filter(note => !missing.includes(note));
  const panelId = useId();
  const [open, setOpen] = useState(false);
  const [selected, setSelected] = useState<string>();
  const [origin, setOrigin] = useState<HTMLButtonElement>();
  const back = useRef<HTMLButtonElement>(null);
  const toggle = useRef<HTMLButtonElement>(null);

  useLayoutEffect(() => {
    if (!open) return;
    const target = selected ? back.current : toggle.current;
    if (selected) target?.focus({ preventScroll: true });
    target?.scrollIntoView({ block: "start" });
  }, [open, selected]);

  function close() {
    setSelected(undefined);
    setOpen(false);
    const target = origin ?? toggle.current;
    target?.focus({ preventScroll: true });
    target?.scrollIntoView({ block: "center" });
    setOrigin(undefined);
  }

  const partial = result.answer_status === "partial";
  const inventoryDate = title.match(/（销量统计截至 (.+)）$/);
  const heading = inventoryDate ? title.slice(0, -inventoryDate[0].length) : title;
  const date = inventoryDate ? "销量统计截至 " + inventoryDate[1] : result.data_as_of && "数据截至 " + result.data_as_of;
  return <>
    <div className="cp-bubble cp-joint">
      <div className="cp-joint-heading">
        <strong>{heading}</strong>
        {date && <span>{date}</span>}
        {partial && <span className="cp-caution">部分回答</span>}
      </div>
      {(["recommendation", "fact", "reference"] as const).map(kind => {
        const rows = claims.filter(claim => claim.kind === kind);
        if (!rows.length) return null;
        return <section className="cp-claims" key={kind} data-kind={kind}>
          <h4>{partial && kind === claims[0].kind && "已查到什么 · "}{groups[kind]}</h4>
          {rows.map((claim, index) => <div className="cp-claim" key={index}>
            <div className="cp-refs">{claim.evidence_ids.map(id =>
              <button key={id} type="button" aria-expanded={selected === id}
                aria-controls={open ? panelId : undefined} aria-label={`查看依据 [${id}]`}
                onClick={event => {
                  if (selected === id) { close(); return; }
                  setOrigin(event.currentTarget);
                  setSelected(id);
                  setOpen(true);
                }}>[{id}]</button>)}</div>
            <div>
              <p>{claim.text}</p>
              {claim.evidence_ids.map(id => {
                const item = sources.get(id)!;
                return item.source_type === "rag_document" && <div className="cp-attribution" key={id}>
                  <BookOpen size={13} /><span>{item.metric}</span><SourceStatus item={item} />
                </div>;
              })}
            </div>
          </div>)}
        </section>;
      })}
      {!!missing.length && <section className="cp-missing">
        <h4>还缺什么</h4>
        {missing.map((text, i) => <p key={i}>{text}</p>)}
      </section>}
      {!!notes.length && <p className="cp-joint-notes">{notes.join(" ")}</p>}
    </div>
    <div className="cp-tools">
      <button ref={toggle} type="button" aria-expanded={open}
        onKeyDown={e => { if (open && e.key === "Escape") { e.stopPropagation(); close(); } }}
        onClick={() => open ? close() : setOpen(true)}>
        <FileSearch size={15} />{open ? "收起分析" : "分析与依据"}<span>{sources.size}</span><ChevronDown size={14} />
      </button>
      <CopySummaryButton text={result.summary} />
      {(partial || !!missing.length) ? <QueryActions edit={edit} requery={requery} /> :
        requery && <button type="button" onClick={requery}><RefreshCw size={14} />重新查询</button>}
    </div>
    {open && <div id={panelId} className="copilot-panel cp-sources" role="region" aria-label="本轮分析与依据"
      onKeyDown={e => {
        if (e.key === "Escape") { e.stopPropagation(); e.preventDefault(); close(); }
      }}>
      {[...sources].filter(([id]) => !origin || selected === id).map(([id, item]) => <section key={id} data-active={id === selected}>
        <button type="button" aria-expanded={selected === id} onClick={() => {
          if (origin) { close(); return; }
          setSelected(selected === id ? undefined : id);
        }}>
          <b>[{id}]</b><span>{item.metric}</span><SourceStatus item={item} /><ChevronDown size={15} />
        </button>
        {selected === id && <div className="cp-source-detail">
          <button ref={back} type="button" onClick={close}><ArrowUpLeft size={14} />{origin ? "返回引用" : "返回回答"}</button>
          {item.source_type === "rag_document" ? <Excerpt item={item} /> : <Metric item={item} />}
        </div>}
      </section>)}
      {!!result.graph_trace?.length && <details>
        <summary>查询过程</summary>
        {result.graph_trace.map((step, i) => <p key={i}>{step.node} · {step.summary}</p>)}
        {result.trace_id && <p>追踪编号 {result.trace_id}</p>}
      </details>}
    </div>}
  </>;
}
