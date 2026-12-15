import { ResponsiveTable } from "@/components/ui/ResponsiveTable";
import { useState } from "react";
import { Badge, Button, erpInputClass } from "@/components/ui/primitives";
import { fmtMoney, type UserProfile } from "@/lib/api";
import type { ProfitResp } from "./DashboardPage";

type AdRow = { currency: string; store_id: string; total_store_sales: number; spend: number };
type Draft = { name: string; scope: string; fields: string[]; version: number; published: boolean };
type State = { approved: boolean; apps: Draft[] };

function read(key: string): State {
  try {
    const state = JSON.parse(localStorage.getItem(key) || "null");
    if (Array.isArray(state?.apps)) return state;
  } catch { /* 仍可预览 */ }
  return { approved: false, apps: [] };
}

export function ModelBuilder({ profit, ads, profile }: {
  profit: ProfitResp | null; ads: AdRow[]; profile: UserProfile;
}) {
  const admin = profile.role === "admin";
  const key = "aether.bi.v1." + profile.user_id;
  const [state, setState] = useState(() => read(key));
  const [name, setName] = useState("经营追踪");
  const [scope, setScope] = useState("store-amz-us · USD");
  const [fields, setFields] = useState(["销售收入", profit ? "贡献利润" : "广告花费"]);
  const [message, setMessage] = useState("");
  const rows = profit ? profit.items : ads;
  const scopes = Array.from(new Set(rows.map(r => r.store_id + " · " + r.currency)));
  const site = scopes.includes(scope) ? scope : scopes[0];
  const selected = rows.filter(r => r.store_id + " · " + r.currency === site);
  const currency = selected[0]?.currency;
  const ids = selected.map(r => "sku_code" in r ? r.sku_code : r.store_id);
  const duplicates = ids.length - new Set(ids).size;
  const valid = selected.length > 0 && !duplicates && ids.every(Boolean);
  const data: Record<string,number> = {};
  for (const row of selected) {
    if ("sku_code" in row) {
      data["销售收入"] = (data["销售收入"] ?? 0) + row.revenue;
      data["贡献利润"] = (data["贡献利润"] ?? 0) + row.contribution_profit;
      data["退款损耗"] = (data["退款损耗"] ?? 0) + row.refund;
      data["广告花费"] = (data["广告花费"] ?? 0) + row.ad_spend;
    } else {
      data["销售收入"] = row.total_store_sales;
      data["广告花费"] = row.spend;
    }
  }
  const parts = Object.keys(data).filter(k => fields.includes(k));
  function persist(next: State, text: string) {
    try {
      localStorage.setItem(key, JSON.stringify(next));
      setState(next);
      setMessage(text);
    } catch { setMessage("浏览器未允许本地保存，请检查存储设置。"); }
  }
  function save() {
    if (!valid || !name.trim() || !parts.length) return;
    const version = state.apps.filter(a => a.name === name.trim() && a.scope === site).length + 1;
    const draft = { name: name.trim(), scope: site, fields: parts, version, published: false };
    persist({ ...state, apps: [...state.apps,draft] }, "已保存草图 v" + version);
  }
  if (!site) return <p>暂无授权站点快照</p>;
  return <div className="space-y-4">
    <section className="bi-panel gap-3">
      <div className="bi-title"><h3>关联模型 · 粒度校验</h3>
        <Badge tone={state.approved ? "emerald" : "amber"}>{state.approved ? "本地模型 v1.0 已核准" : "待管理员核准"}</Badge>
      </div>
      <p>按店铺和币种分组，{profit ? "每个 SKU 在七天财务快照内仅汇总一次" : "每个站点只取一份 SP 广告快照"}，避免重复计算。</p>
      <ResponsiveTable className="d-table"><thead><tr><th>关系</th><th>关联键</th><th>粒度</th><th>检查结果</th></tr></thead>
        <tbody>{[["店铺 → 销售","store_id","店铺 × 原币"],["商品 → 销售明细","sku_id","内部 SKU"],["广告报告 → 店铺","store_id","站点 × 归因周期"],["财务快照 → 商品","sku_id","SKU × 币种"]].map(([label,k,v])=>
          <tr key={label}><td>{label}</td><td>{k}</td><td>{v}</td><td>按主键聚合</td></tr>)}</tbody></ResponsiveTable>
      <div className="d-note">{site} · {ids.length} 条记录 · 重复键 {duplicates} · 缺失键 {ids.filter(id=>!id).length}</div>
      {admin && <div><Button size="sm" disabled={!valid || state.approved} onClick={() => {
        if (window.confirm("确认已复核聚合粒度和站点权限，在本机核准关联模型？"))
          persist({ ...state, approved:true }, "本地演示模型已核准");
      }}>核准并发布关联模型</Button></div>}
    </section>
    <section className="bi-panel gap-4">
      <div className="bi-title"><h3>应用创作 · 自定义仪表板</h3></div>
      <p>草图和发布状态仅在当前浏览器和当前账号下可见。预览按当前授权重新取数。</p>
      <div className="grid gap-4 sm:grid-cols-2">
        <label>应用名称<input className={erpInputClass} maxLength={36} value={name} onChange={e => setName(e.target.value)} /></label>
        <label>可见范围<select className={erpInputClass} value={site} onChange={e => setScope(e.target.value)}>
          {scopes.map(s => <option key={s}>{s}</option>)}
        </select></label>
      </div>
      <div className="flex flex-wrap gap-4">{Object.keys(data).map(k => <label key={k}>
        <input type="checkbox" checked={fields.includes(k)} onChange={e => setFields(e.target.checked ? [...fields,k] : fields.filter(f => f !== k))}/> {k}
      </label>)}</div>
      {valid ? <div className="grid gap-3 sm:grid-cols-2">{parts.map(k => <div key={k} className="rounded-xl bg-indigo-50 p-4">
        {k}<strong className="block text-xl">{fmtMoney(data[k],currency)}</strong>
      </div>)}</div> : <p>请核对缺失或重复的关联键。</p>}
      <div><Button disabled={!valid || !name.trim() || !parts.length} onClick={save}>保存仪表板草图</Button> {message}</div>
      {state.apps.map((app,i) => app.scope === site && <div className="flex flex-wrap items-center gap-3 border-t border-slate-200 pt-3" key={i}>
        <b>{app.name} · v{app.version}</b>{app.fields.join(" / ")} · {app.published ? "已发布" : "草图"}
        <Button size="sm" variant="outline" onClick={() => { setFields(app.fields); setName(app.name); setMessage("预览 v" + app.version); }}>预览</Button>
        {admin && !app.published && <Button size="sm" disabled={!valid || !state.approved} onClick={() => {
          if (window.confirm("确认在本机发布此版本？")) persist({ ...state, apps: state.apps.map((a,j) => j === i ? {...a,published:true} : a) }, "已发布本地版本");
        }}>复核并发布</Button>}
      </div>)}
    </section>
  </div>;
}
