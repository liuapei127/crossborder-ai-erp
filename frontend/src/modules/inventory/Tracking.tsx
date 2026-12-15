import { ResponsiveTable } from "@/components/ui/ResponsiveTable";
import { useState } from "react";
import { AccessibleModal, Badge, Button, Card } from "@/components/ui/primitives";
import { useRecord } from "@/lib/useRecord";

type EventRow = {
  id: string; sequence: number; stage: string; detail: string; eta: string | null; at: string;
  exception: string; author: string; owner: string;
};
type Shipment = {
  id: string; shipment_type: string; shipment_no: string; sku_code: string; warehouse_code: string;
  can_edit_tracking: boolean; qty: number; received_qty: number; carrier: string; tracking_no: string; nodes?: EventRow[];
  estimated_eta: string | null; planned_eta: string | null; delay_days: number | null; status: string;
};
type Risk = { id: string; cover_days: number | null; stockout_gap_days: number | null; available: number | null };
const descriptions: Record<string,string> = {
  已揽收: "华东口岸干线已起运（演示）",
  干线起运: "华东口岸干线已起运，承运商回传提单（演示）",
  目的港清关: "抵达目的港清关查验中，待放行预约派送（演示）",
  查验延误: "目的港海关查验顺延，预计到货日推迟（演示）",
  预约派送: "清关已放行，已向目的仓预约派送时段（演示）",
  已到达目的仓: "货物已抵目的仓等待上架，请前往库存仓储核实签收（演示）",
};

function TrackDialog({ s, flag, close, saved }: {s: Shipment; flag: boolean; close: ()=>void; saved: ()=>void}) {
  const [stage, setStage] = useState("已揽收");
  const [detail, describe] = useState(flag ? "已联系承运商提供清关查验回执（演示）" : descriptions[stage]);
  const [exception, mark] = useState("无异常");
  const latest = s.nodes?.[0];
  const { busy, error, submit } = useRecord("/api/inventory/shipments/" + s.id + "/tracking", saved);
  const owner = <label><span>责任跟进人</span><input required name="owner" maxLength={64} defaultValue={latest?.owner || "物流专员"}/></label>;
  const reason = <label><span>{flag ? "异常标记" : "异常原因标记（可选）"}</span>
    <select value={exception} onChange={e=>mark(e.target.value)}>
      {["无异常","目的港清关查验","港口拥堵滞留","预约派送排队",flag?"短收待核对":"航司甩柜顺延"].map(v=>
        <option key={v} value={v}>{flag && v==="无异常" ? "无异常（解除异常）" : v}</option>)}
    </select></label>;
  return <AccessibleModal title={(flag ? "异常原因与跟进人 · " : "录入头程轨迹节点 · ")+s.shipment_no}
    onClose={close} footer={<>
      <Button variant="outline" onClick={close}>取消</Button>
      <Button type="submit" form="add-node" disabled={busy || !detail.trim()}>{flag?"保存异常标记":"保存轨迹节点"}</Button>
    </>}>
    <form id="add-node" className="record-form" onSubmit={e=>{
      e.preventDefault();
      const form = new FormData(e.currentTarget);
      void submit({ sequence: latest?.sequence ?? 0, stage: flag ? "异常更新" : stage, detail, exception,
        owner: form.get("owner"), eta: form.get("eta") || null });
    }}>
      {flag ? <>{reason}{owner}</> : <>
        <div className="d-note">{s.shipment_no} · {s.sku_code} → {s.warehouse_code} · 当前 ETA　{s.estimated_eta || "待确认"}。
          录入节点将同步更新 ETA，并触发 Agent 07 实时风险分析。</div>
        <div className="d-fields">
          <label><span>节点状态</span><select value={stage} onChange={e=>{
            const value=e.target.value;
            setStage(value);
            describe(descriptions[value]);
            mark(value==="查验延误" ? "目的港清关查验" : "无异常");
          }}>{Object.keys(descriptions).map(k=><option key={k}>{k}</option>)}</select></label>
          <label><span>更新后头程 ETA（可选）</span><input name="eta" type="date" min="2026-11-11" defaultValue={s.estimated_eta || ""}/></label>
        </div>
      </>}
      <label><span>{flag ? "异常核实说明" : "地点 / 承运说明（必填）"}</span>
        <input required value={detail} maxLength={255} onChange={e=>describe(e.target.value)}/></label>
      {!flag && <div className="d-fields">{reason}{owner}</div>}
      {error && <p role="alert">{error}</p>}
    </form>
  </AccessibleModal>;
}

const days = (n?: number | null) => n == null ? "待确认" : n.toFixed(1)+" 天";
function status(s: Shipment) {
  if (s.status==="delivered") return <Badge tone="emerald">已签收</Badge>;
  if ((s.delay_days ?? 0)>0) return <Badge tone="rose">延误 {s.delay_days} 天</Badge>;
  if (s.nodes?.[0] && s.nodes[0].exception!=="无异常") return <Badge tone="rose">异常</Badge>;
  return <Badge tone="indigo">{s.estimated_eta?"运输中":"待确认"}</Badge>;
}

export function Tracking({shipments, selected, pick, risks, saved, bills, canBill}: {
  shipments: Shipment[]; selected: string; pick: (id:string)=>void; risks: Risk[];
  saved: ()=>void; bills: (id:string)=>void; canBill: boolean;
}) {
  const [inbound, switchType] = useState(true);
  const [dialog, open] = useState<"add"|"flag"|null>(null);
  const heads = shipments.filter(x=>x.shipment_type==="fba_inbound");
  const last = shipments.filter(x=>x.shipment_type==="sales_fulfillment");
  const list = inbound ? heads : last;
  const target = list.find(x=>x.id===selected) ?? list[0];
  const risk = risks.find(r=>r.id===target?.id);
  const nodes = target?.nodes || [];
  const latest = nodes[0];
  const canEdit = target?.can_edit_tracking === true;
  return <>
    <div className="d-note mb-4">头程补仓 ETA 与销售客户尾程妥投 ETA 严格分开计算与展示。无承运节点时标注“暂无承运节点”，绝不虚构轨迹或预计到达时间。</div>
    <div className="d-chips track-tabs">
      <button aria-pressed={inbound} onClick={()=>switchType(true)}>跨境头程货件（补仓 ETA）· {heads.length}</button>
      <button aria-pressed={!inbound} onClick={()=>switchType(false)}>销售客户尾程包裹（妥投 ETA）· {last.length}</button>
    </div>
    <div className="grid items-start gap-3.5 lg:grid-cols-[minmax(0,1.1fr)_minmax(0,1fr)]">
      <Card><div className="d-head"><div><h3>{inbound ? "跨境头程货件列表" : "销售客户尾程包裹"}（点击切换）</h3>
        <p>{inbound ? "实时汇总期初头程与调拨发运货件" : "按发货记录核对妥投进度"}</p></div></div>
        <div className="overflow-auto"><ResponsiveTable className="track-list"><thead>
          <tr><th>货件单号</th><th>SKU</th><th>实收/已发</th><th>{inbound?"头程":"妥投"} ETA / 节点</th><th>状态</th></tr></thead>
          <tbody>{list.map(s=><tr key={s.id} className={s===target?"bg-indigo-50":""}>
            <td><button className="v-link" onClick={()=>pick(s.id)}>{s.shipment_no}</button><small>{s.carrier}</small></td>
            <td><b>{s.sku_code.replace("SKU-","")}</b><small>{s.warehouse_code}</small></td>
            <td>{s.received_qty}/{s.qty}<small>在途 {s.qty-s.received_qty}</small></td>
            <td>{s.estimated_eta || "ETA 待确认"}<small>{s.nodes?.[0]?.stage || "暂无承运节点"}</small></td>
            <td>{status(s)}</td></tr>)}</tbody></ResponsiveTable></div>
        {!list.length && <p>暂无该类货件</p>}
      </Card>
      {target && <Card>
        <div className="d-head"><div><h3>{target.shipment_no}　{status(target)}</h3>
          <p>{target.sku_code} · {target.warehouse_code} · 承运商 {target.carrier} · 追踪号 {target.tracking_no||"待回传"}</p></div></div>
        <div className="flex flex-wrap gap-2">
          {canEdit && <><Button size="sm" onClick={()=>open("add")}>录入轨迹节点</Button>
            <Button size="sm" variant="outline" onClick={()=>open("flag")}>标记异常</Button></>}
          {canBill && inbound && <Button size="sm" variant="outline" onClick={()=>bills(target.id)}>登记运费账单</Button>}
        </div>
        <div className="d-stats track-stats">
          <div>已发 / 实收 / 仍在途<strong>{target.qty} / {target.received_qty} / {target.qty-target.received_qty}</strong>{inbound?"头程单据":"销售发运"}</div>
          <div>延误天数<strong>{target.delay_days==null?"待确认":Math.max(target.delay_days,0)+" 天"}</strong>原计划 {target.planned_eta || "待确认"}</div>
          {inbound && <div>目的仓当前覆盖<strong>{days(risk?.cover_days)}</strong>可用 {risk?.available ?? "—"} 件</div>}
          <div>{inbound?"预计断货空窗":"预计妥投"}<strong>{inbound ? days(risk?.stockout_gap_days) : target.estimated_eta || "待确认"}</strong>预计 {target.estimated_eta || "待确认"}</div>
        </div>
        {latest && latest.exception !== "无异常" && <p className="d-note">当前异常标记　{latest.exception} · 责任跟进人　{latest.owner}</p>}
        <h3 className="my-3 font-bold">承运轨迹事件流（{nodes.length} 条）</h3>
        {!nodes.length && <p className="d-note">暂无承运节点</p>}
        {nodes.map(n=><div className="track-node" key={n.id} data-alert={n.exception!=="无异常"}>
          <b>{n.stage}</b>　<small>{n.id} · {n.at.slice(0,16).replace("T"," ")}</small>
          {n.eta && <Badge tone="indigo">更新 ETA {n.eta}</Badge>}
          <p>{n.detail}</p><small>记录人　{n.author} · {n.owner} · {n.exception}</small>
        </div>)}
        {dialog && canEdit && <TrackDialog s={target} flag={dialog==="flag"} close={()=>open(null)}
          saved={()=>{open(null);saved();}}/>}
      </Card>}
    </div>
  </>;
}
