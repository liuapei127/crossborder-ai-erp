import { useEffect, useRef, useState } from "react";
import { ChevronDown, Database, LoaderCircle, ShieldCheck } from "lucide-react";
import type { AIScenarioResponse, UserProfile } from "@/lib/api";
import { useAgentStream } from "./AgentStream";
import { Button } from "@/components/ui/primitives";
import { CopilotRecords } from "./CopilotRecords";
import "./sql-query.css";

const scopeNames: Record<string, string> = {
  "store-amz-us": "美国站", "store-amz-uk": "英国站", "wh-sz-cn": "深圳仓",
  "wh-fba-us": "美西仓", "wh-fba-uk": "英国仓",
};

export function queryScope(profile: UserProfile) {
  const scope = (ids: string[], type: string) => profile.role === "admin" || ids.includes("*")
    ? "全部" + type : ids.length ? ids.map(id => scopeNames[id] ?? id).join("、") : "未授权" + type;
  const parts = [profile.job_title || profile.display_name, scope(profile.allowed_store_ids, "店铺")];
  if (profile.allowed_modules.includes("inventory")) parts.push(scope(profile.allowed_warehouse_ids, "仓库"));
  return parts.join(" · ");
}

function formatCell(value: string, title: string) {
  return /库存|数量|销量|件数|次数|订单数/.test(title) ? value.replace(/\.00$/, "") : value;
}

export function SqlResult({ result }: { result: AIScenarioResponse }) {
  const data = result.sql_result;
  const [active, setActive] = useState<number | null>(null);
  const panel = useRef<HTMLDivElement>(null);
  const groups = data?.details;
  const showDetails = groups?.some(group => group.items.length);
  const selected = active === null ? null : groups?.[active];
  useEffect(() => { setActive(null); }, [result]);
  useEffect(() => {
    if (active !== null) panel.current?.querySelector(".cp-record-heading")?.scrollIntoView({ block: "nearest" });
  }, [active]);
  const local = result.model_used === "local-sql-rules";
  return <section className="sql-result" aria-label="问数结果">
    <div className="sql-line">
      <strong>{result.summary}</strong>
      {data && <span>{local ? "离线规则生成" : result.model_used === "validated-query" ? "沿用统计口径，已重新查询" : result.model_used}</span>}
    </div>
    {!!data?.rows.length && <div className="sql-scroll">
      <table aria-label="经营统计结果">
        <thead><tr>{data.columns.map((column, i) => <th scope="col" key={i}>{column}</th>)}
          {showDetails && <th scope="col">来源</th>}</tr></thead>
        <tbody>{data.rows.map((row, i) => <tr key={i} data-selected={active === i}>
          {row.map((cell, j) => <td key={j}>{formatCell(cell, data.columns[j])}</td>)}
          {showDetails && <td>{!!groups?.[i]?.items.length && <button type="button" className="sql-expand"
            aria-label={`第 ${i + 1} 组明细`} aria-expanded={active === i}
            onClick={() => setActive(active === i ? null : i)}>
            {active === i ? "收起" : "明细"}<ChevronDown size={14} />
          </button>}</td>}
        </tr>)}</tbody>
      </table>
    </div>}
    {selected && active !== null && data && <div className="sql-detail" ref={panel}>
      <CopilotRecords list={{ ...selected, heading: [
        ...data.rows[active].map((v, i) => data.columns[i] === "SKU" ? v : data.columns[i] + " " + formatCell(v, data.columns[i])),
        selected.heading,
      ].join(" · ") }} />
    </div>}
    {result.limitations.map(note => <p key={note}>{note}</p>)}
    {data && <details>
      <summary><Database size={14}/>查看生成的 SQL<ChevronDown size={14}/></summary>
      <p>以下为逻辑查询。执行前，服务端还会限定授权范围、日期、分组和最多 50 行结果。</p>
      <pre>{data.sql}</pre>
      <small>查询追踪号　{result.trace_id}</small>
    </details>}
  </section>;
}

export function SqlQuery({ profile }: { profile: UserProfile }) {
  const can = (module: UserProfile["allowed_modules"][number]) => profile.allowed_modules.includes(module);
  const examples = [
    can("sales") && profile.can_view_money && "近7天按 SKU 汇总销售额，按销售额降序取前5名",
    can("inventory") && "按仓库统计可用库存和在途数量",
    can("ads") && profile.can_view_money && "近7天按 SKU 汇总广告花费，按花费降序",
    can("finance") && profile.can_view_cost && profile.can_view_money && "按站点统计近7天贡献利润",
  ].filter((q): q is string => !!q);
  const [question, setQuestion] = useState(examples[0] ?? "");
  const [result, setResult] = useState<AIScenarioResponse | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const stream = useAgentStream();

  function edit(q: string) {
    setQuestion(q);
    setResult(null);
    setError("");
  }

  async function run() {
    if (busy || !question.trim()) return;
    setBusy(true);
    setResult(null);
    setError("");
    try {
      const data = await stream.chat({ question: question.trim(), query_mode: "nl2sql" });
      if (data.route !== "nl2sql") throw new Error("当前后端尚未启用 SQL 问数。");
      setResult(data);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return <div className="sql-query">
    <div className="sql-line">
      <span className="sql-scope"><ShieldCheck size={15}/>{queryScope(profile)}</span>
      <span>库存为当前快照，其他报表默认取最新 7 天</span>
    </div>
    {examples.length ? <>
      <form onSubmit={e => { e.preventDefault(); void run(); }}>
        <input aria-label="输入统计问题" value={question} disabled={busy} maxLength={360}
          placeholder="输入指标、分组方式和时间范围" onChange={e => edit(e.target.value)} />
        <Button type="submit" disabled={busy || !question.trim()}>
          {busy ? <LoaderCircle size={15} className="animate-spin"/> : <Database size={15}/>}
          {busy ? "正在查询" : "生成 SQL 并查询"}
        </Button>
      </form>
      <div className="sql-examples">{examples.map(q => <button key={q} type="button" disabled={busy}
        aria-pressed={q === question} onClick={() => edit(q)}>{q}</button>)}</div>
    </> : <p>当前岗位没有可查询的报表。</p>}
    {error && <p className="text-rose-800" role="alert">{error}</p>}
    {stream.preview}
    {result && <SqlResult result={result}/>}
  </div>;
}
