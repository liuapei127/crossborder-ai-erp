import { useEffect, useState, type ComponentProps } from "react";
import { createPortal } from "react-dom";
import { History, Maximize2, Minimize2, Minus, PanelTopOpen } from "lucide-react";
import { AccessibleModal, Button } from "@/components/ui/primitives";
import { apiFetch, getCurrentDemoUser } from "@/lib/api";
import "./agent-dialog.css";

type Props = ComponentProps<typeof AccessibleModal> & {
  busy?: boolean;
  dirty?: boolean;
  locked?: boolean;
  scenario?: string;
};

interface Trace {
  trace_id: string;
  user_id: string;
  scenario: string;
  created_at: string;
  status: string;
  latency_ms: number | null;
}

function RunHistory({scenario}: {scenario: string}) {
  const [rows, setRows] = useState<Trace[]>();
  const [error, setError] = useState(false);
  useEffect(() => {
    let active = true;
    const user = getCurrentDemoUser();
    apiFetch<{items: Trace[]}>("/api/ai/traces?limit=100").then(({items}) => {
      if (active) setRows(items.filter(r => r.scenario === scenario && r.user_id === user));
    }).catch(() => { if (active) setError(true); });
    return () => { active = false; };
  }, [scenario]);
  return <section className="space-y-3 rounded-xl bg-white p-4 text-sm">
    <h3 className="font-semibold">我的执行记录</h3>
    <p className="text-xs text-slate-600">从最近 100 条可见记录中筛选。仅显示执行信息，业务数据需重新查询。</p>
    {error ? <p role="alert">记录读取失败，请稍后重试。</p> : !rows ? <p role="status">读取中…</p> :
      !rows.length ? <p>暂无对应记录。</p> : rows.map(row => <div key={row.trace_id} className="flex flex-wrap gap-3 border-t border-slate-200 pt-3">
        <time>{row.created_at.replace("T", " ").slice(0, 19)}</time><b>{row.status}</b>
        {row.latency_ms != null && <span>{row.latency_ms} ms</span>}<code className="text-xs text-slate-600">{row.trace_id}</code>
      </div>)}
  </section>;
}

export function DiagnosisStart({scope, goal, onStart}: {scope: string; goal: string; onStart: () => void}) {
  return <section className="space-y-4 rounded-xl bg-white p-5">
    <h3 className="font-semibold text-slate-900">{goal}</h3>
    <p className="text-sm text-slate-700">诊断范围：{scope}</p>
    <Button onClick={onStart}>开始诊断</Button>
  </section>;
}

export function AgentDialog({
  title, subtitle = "演示数据", headerActions, dialogClassName = "", onClose,
  busy, dirty, locked, scenario, children, ...props
}: Props) {
  const [full, setFull] = useState(false);
  const [mini, setMini] = useState(false);
  const [history, setHistory] = useState(false);
  function close() {
    if (locked) return;
    if (dirty && !window.confirm("关闭后将丢弃未保存的修改。确定关闭吗？")) return;
    onClose();
  }
  return <>
    <AccessibleModal {...props} title={title} subtitle={subtitle} minimized={mini}
      dialogClassName={`agent-window ${full ? "agent-full" : ""} ${dialogClassName}`}
      onClose={close}
      headerActions={<div className="agent-window-tools">
        {headerActions}
        {scenario && <button type="button" disabled={locked} title={history ? "返回工作区" : "执行历史"}
          aria-label={history ? "返回工作区" : "执行历史"} aria-pressed={history} onClick={() => setHistory(!history)}><History size={16}/></button>}
        <button type="button" title="最小化" aria-label="最小化" disabled={locked} onClick={() => setMini(true)}><Minus size={16}/></button>
        <button type="button" title={full ? "退出全屏" : "全屏"} aria-label={full ? "退出全屏" : "全屏"}
          onClick={() => setFull(!full)}>{full ? <Minimize2 size={16}/> : <Maximize2 size={16}/>}</button>
      </div>}
    >
      {scenario && history && <>
        <Button className="mb-3" variant="outline" size="sm" onClick={()=>setHistory(false)}>← 返回工作区</Button>
        <RunHistory key={scenario} scenario={scenario}/>
      </>}
      {scenario ? <div hidden={history}>{children}</div> : children}
    </AccessibleModal>
    {mini && createPortal(
      <button type="button" className="agent-restore" onClick={() => setMini(false)}>
        <PanelTopOpen size={17}/><span>{title}</span>{busy ? "处理中…" : "恢复"}
      </button>, document.body)}
  </>;
}
