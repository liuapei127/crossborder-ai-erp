import { ResponsiveTable } from "@/components/ui/ResponsiveTable";
import { useEffect, useState } from "react";
import { AccessibleModal, Badge, Button } from "@/components/ui/primitives";
import { apiFetch, fmtMoney } from "@/lib/api";
import { useRecord } from "@/lib/useRecord";

interface Version {
  version: number; amount: number; author: string; at: string; reason: string;
}
interface Goal {
  id: string; unit: string; done: number; band: number;
  average: number | null; forecast: number | null; versions: Version[];
}
const ver = (n: number) => "v" + (n / 10).toFixed(1);
const name = (g: Goal) => g.id === "A500" ? "A500 清仓专项目标" : g.id + " / " + g.unit + " · 12 月销售目标";
const stamp = (v: Version) => v.at.slice(0, v.version === 10 ? 10 : 16).replace("T", " ");

function Publish({ goal, close, saved }: {goal: Goal; close: () => void; saved: (row: Goal) => void}) {
  const current = goal.versions[goal.versions.length - 1];
  const [amount, setAmount] = useState(String(current.amount));
  const [reason, setReason] = useState("");
  const { busy, error, submit } = useRecord("/api/system/goals/" + goal.id, saved);
  const step = goal.unit === "件" ? 1 : 0.01;
  return <AccessibleModal title={"调整目标 · " + name(goal)} onClose={close} footer={<>
    <Button variant="outline" onClick={close}>取消</Button>
    <Button type="submit" form="publish-goal" disabled={busy}>确认发布 {ver(current.version + 1)}</Button>
  </>}>
    <form id="publish-goal" className="record-form" onSubmit={e => {
      e.preventDefault();
      void submit({ version: current.version, amount, reason: reason.trim() });
    }}>
      <div className="d-note">原版 {ver(current.version)} 保留，累计完成不变。</div>
      <label><span>新目标 · {goal.unit}</span><input type="number" required min={step} step={step} value={amount}
        onChange={e => setAmount(e.target.value)} /></label>
      <label><span>纠偏动作 / 调整依据</span><input required maxLength={120} value={reason}
        onChange={e => setReason(e.target.value)} /></label>
      {error && <p role="alert">{error}</p>}
    </form>
  </AccessibleModal>;
}

function GoalCard({ g, edit }: {g: Goal; edit?: () => void}) {
  const [basis, showBasis] = useState(false);
  const latest = g.versions[g.versions.length-1];
  const value = (n: number) => g.unit === "件" ? n + " 件" : fmtMoney(n, g.unit);
  const rate = g.done / latest.amount * 100;
  const percent = rate.toFixed(1) + "%";
  const gap = Math.max(0, latest.amount - g.done);
  return <section className="d-pad goal-card">
    <div className="d-head">
      <div><h3>{name(g)}　<Badge tone="indigo">{ver(latest.version)}</Badge></h3>
        <p>{latest.reason} · {latest.author} · {stamp(latest)}</p></div>
      {edit && <Button size="sm" variant="outline" onClick={edit}>调整目标并发布</Button>}
      <Button size="sm" variant="outline" aria-expanded={basis} onClick={()=>showBasis(!basis)}>✦ 查看计算依据</Button>
    </div>
    <div className="d-stats">
      <div>目标<strong>{value(latest.amount)}</strong></div>
      <div>已完成<strong>{value(g.done)}</strong></div>
      {g.forecast != null && <div>达成率<strong>{percent}</strong></div>}
      <div>算术差额<strong>{value(gap)}</strong></div>
    </div>
    {g.forecast != null && <div className="goal-bar"><i style={{width: Math.min(rate,100)+"%"}} /></div>}
    <div className="d-note"><b>✦ Agent 11 · AI-027　</b>
      {g.forecast == null || g.average == null ? <>无历史节奏，仅显示算术差额 {value(gap)}。请负责人补充清仓记录。</> : <>
        已完成 {value(g.done)}（{percent}）＋ 日均 {value(g.average)} × 20 天 ＝ 预测 {value(g.forecast)}。
        {g.band > 0 && <>演示情景区间 {value(g.forecast-g.band)} ～ {value(g.forecast+g.band)}（按日均上下浮动 500）。</>}
        <Badge tone={g.forecast < latest.amount ? "rose" : "emerald"}>{g.forecast < latest.amount
          ? "预计缺口 " + value(latest.amount-g.forecast) : "预计达标"}</Badge>{" "}
        {g.id === "US" ? "EX-001 广告效率下滑，运营主管复核投放。" : "EX-002 断货空窗可能拖累销量，请负责人核实到仓日。"}
      </>}
      {basis && <p className="mt-2">截至 2026-12-11，按 12 月累计演示数据计算。差额为当前目标减去已完成数，最低为零。
        {g.forecast != null && "达成率 = 已完成 ÷ 当前目标。预测 = 已完成 ÷ 11 × 31，计算时保留完整精度。"}</p>}
    </div>
    <details><summary>版本历史 · {g.versions.length} 版</summary>
      <div className="overflow-auto"><ResponsiveTable><thead><tr><th>版本</th><th>目标</th><th>发布人</th><th>发布时间</th><th>纠偏动作</th></tr></thead>
        <tbody>{g.versions.map(v=><tr key={v.version}><td>{ver(v.version)}</td><td>{value(v.amount)}</td>
          <td>{v.author}</td><td>{stamp(v)}</td><td>{v.reason}</td></tr>)}</tbody></ResponsiveTable></div>
    </details>
  </section>;
}

export function Goals({ admin }: {admin: boolean}) {
  const [goals, update] = useState<Goal[]>([]);
  const [target, edit] = useState<Goal | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    apiFetch<{items: Goal[]}>("/api/system/goals").then(r => {
      if (live) update(r.items);
    }).catch(e => { if (live) setError(e.message); });
    return () => { live = false; };
  }, []);
  return <div className="pt-2.5">
    <div className="d-note mb-4">12 月目标独立于 7 天快照 · 截至第 11 天，剩余 20 天。竖线为时间进度 35.5%，按当前日均外推。发布新版本不覆盖历史。</div>
    {error && <p role="alert">{error}</p>}
    {goals.map(g => <GoalCard key={g.id} g={g} edit={admin ? () => edit(g) : undefined} />)}
    {target && <Publish goal={target} close={()=>edit(null)} saved={row=>{
      update(prev => prev.map(g => g.id === row.id ? row : g));
      edit(null);
    }} />}
  </div>;
}
