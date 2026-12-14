import { useEffect, useState } from "react";
import { AccessibleModal, Button, Card } from "@/components/ui/primitives";
import { apiFetch, fmtMoney } from "@/lib/api";
import { useRecord } from "@/lib/useRecord";

type Sku = {
  id: string; sku_code: string; title: string; sale_price: number | null;
  currency: string; specs?: {material?: string; box_cm?: number[]};
};
type Store = {id: string; currency: string; marketplace: string};
type Snapshot = {
  id: string; asin: string; price: number; currency: string; source: string;
  captured_at: string; rating: string; specs: string; author: string;
};

function Capture({ sku, store, close, saved }: {sku: Sku; store: Store; close: () => void; saved: (s: Snapshot) => void}) {
  const { busy, error, submit } = useRecord("/api/catalog/skus/" + sku.id + "/competitors", saved);
  const today = new Date();
  const date = new Date(today.getTime() - today.getTimezoneOffset()*60000).toISOString().slice(0,10);
  return <AccessibleModal title={"人工登记授权竞品快照 · " + sku.sku_code} onClose={close} footer={<>
    <Button variant="outline" onClick={close}>取消</Button>
    <Button form="capture-competitor" type="submit" disabled={busy}>保存授权快照</Button>
  </>}>
    <form id="capture-competitor" className="record-form" onSubmit={e => {
      e.preventDefault();
      void submit({ ...Object.fromEntries(new FormData(e.currentTarget)), store_id: store.id });
    }}>
      <div className="d-fields">
        <label><span>竞品 ASIN</span><input name="asin" required maxLength={32} pattern="[A-Za-z0-9]+"
          defaultValue={"B0COMP" + sku.sku_code.replace(/^(SKU-)/,"").replace(/[^a-z0-9]/gi,"").slice(0,26)} /></label>
        <label><span>竞品价格（{store.currency}）</span><input type="number" name="price" required min="0.01" step="0.01"
          defaultValue={sku.currency === store.currency && sku.sale_price != null ? (sku.sale_price+2).toFixed(2) : ""} /></label>
        <label><span>抓取日期</span><input type="date" name="captured_at" required defaultValue={date} max={date} /></label>
        <label><span>评分 / 评数</span><input name="rating" maxLength={80} defaultValue="4.4 ★ (120 评)" /></label>
      </div>
      <label><span>授权来源说明（必填）</span><input name="source" maxLength={255} required defaultValue="Amazon 公开商品页人工授权记录（演示）" /></label>
      <label><span>竞品材质 / 尺寸摘要</span><input name="specs" maxLength={255} defaultValue="竞品标注材质与尺寸摘要（演示）" /></label>
      {error && <p role="alert">{error}</p>}
    </form>
  </AccessibleModal>;
}

function compare(sku: Sku, row: Snapshot) {
  if (sku.sale_price == null || row.currency !== sku.currency) return "缺少本站同币种售价，暂不比较";
  const cents = Math.round(sku.sale_price*100) - Math.round(row.price*100);
  return cents === 0 ? "与竞品同价" : (cents > 0 ? "高于" : "低于") + "竞品 " + fmtMoney(Math.abs(cents)/100, row.currency);
}

export function Competitors({ sku, stores, edit }: {sku: Sku; stores: Store[]; edit: boolean}) {
  const [selected, pick] = useState("");
  const store = stores.find(s=>s.id === selected) ?? stores.find(s=>s.currency === sku.currency) ?? stores[0];
  const storeId = store?.id;
  const [rows, update] = useState<Snapshot[] | null>(null);
  const [error, report] = useState("");
  const [open, show] = useState(false);
  useEffect(() => {
    if (!storeId) return;
    let live = true;
    report("");
    update(null);
    apiFetch<{items: Snapshot[]}>("/api/catalog/skus/" + sku.id + "/competitors?store_id=" + encodeURIComponent(storeId))
      .then(r => { if (live) update(r.items); })
      .catch(e => { if (live) report(e.message); });
    return () => { live = false; };
  }, [sku.id, storeId]);
  const first = rows?.[0];
  return <>
    <Card>
      <div className="d-head"><div><h3>{sku.sku_code} 竞品监控快照（授权采集边界）</h3>
        <p>仅展示带明确授权来源与抓取日期的静态快照，本地不调用外部爬虫。</p></div>
        {stores.length > 1 && <select value={storeId} aria-label="竞品站点" onChange={e=>{update(null); pick(e.target.value);}}>
          {stores.map(s=><option key={s.id} value={s.id}>{s.marketplace} / {s.currency}</option>)}</select>}
        {edit && store && <Button variant="outline" disabled={!rows} onClick={()=>show(true)}>人工登记授权竞品快照</Button>}
      </div>
      {error ? <p role="alert">{error}</p> : !store ? <p>待补资料 · 请先关联授权站点 Listing。</p> :
        !rows ? <p>正在读取授权快照…</p> : !first && <p className="d-note">待补资料 · {sku.sku_code} 暂无授权竞品快照。缺少来源时不推测价格、销量或市场行情。</p>}
      {rows?.map(row=><div className="snapshot-pair" key={row.id}>
        <section><b>我方 {sku.sku_code} · {sku.title}</b>
          <p>售价　<b>{sku.sale_price == null ? "待补" : fmtMoney(sku.sale_price, sku.currency)}</b>（{compare(sku,row)}）</p>
          <p>材质　{sku.specs?.material || "待补"} · 尺寸　{sku.specs?.box_cm?.join("×") ? sku.specs.box_cm.join("×")+" cm（包装）" : "待工厂实测补录"}</p></section>
        <section><b>授权竞品快照 · {row.id}（{row.asin}）</b>
          <p>竞品价　<b>{fmtMoney(row.price, row.currency)}</b> · 评分　{row.rating || "待补"}</p>
          <p>材质及尺寸　{row.specs || "待补"}</p>
          <p>授权来源　{row.source} · 抓取日期　<b>{row.captured_at}</b> · 登记人　{row.author}</p></section>
      </div>)}
    </Card>
    <div className="d-note snapshot-summary"><b>✦ Agent 03 · {sku.sku_code} 竞品对比与边界声明</b>
      <div><p>依据<br/>{first ? first.id + " · " + first.captured_at : "待补资料"}</p>
        <p>建议<br/>{first ? compare(sku,first)+"，请核实双方尺寸与材质。" : "请先核实快照及授权来源。"}</p>
        <p>缺失信息<br/>竞品销量与广告竞价（未授权采集）</p>
        <p>待确认人<br/>运营人员</p></div>
    </div>
    {open && store && <Capture sku={sku} store={store} close={()=>show(false)} saved={row=>{
      update(prev=>[row,...(prev ?? [])].sort((a,b)=>b.captured_at.localeCompare(a.captured_at)));
      show(false);
    }} />}
  </>;
}
