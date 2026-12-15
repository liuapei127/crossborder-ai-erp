import { ResponsiveTable } from "@/components/ui/ResponsiveTable";
import { useState } from "react";
import { apiFetch, exportCsv } from "@/lib/api";
import { AccessibleModal, Button, Card, CardHeader } from "@/components/ui/primitives";
import { packs, points } from "./reviewIndex";
import { validOrderPrice } from "../sales_ads/orderQueue";

export function IndexDialog({type,close}:{type:"packs"|"points";close:()=>void}){
  const [query,setQuery]=useState("");
  const entries=type==="packs"?packs:points;
  const fields=type==="packs"?["编号","需求","关联场景"]:["编号","业务域","功能","AI 辅助","人工复核","关联需求"];
  const filtered=entries.filter(r=>r.join(" ").toLowerCase().includes(query.trim().toLowerCase()));
  return <AccessibleModal maxWidth="max-w-6xl" title={type==="packs"?"28 个 AI 需求包 · 评审索引":"13 个业务域 · 123 项功能核对表"}
    subtitle="V2.14 原型需求清单，实测结果见人工测试中心。" onClose={close}>
    <div className="v-row"><input value={query} onChange={e=>setQuery(e.target.value)} placeholder="搜索编号、功能或模块"/>
      {filtered.length} 项 <Button onClick={()=>exportCsv(type+".csv",fields,filtered)}>下载核对表</Button></div>
    <div className="overflow-auto"><ResponsiveTable className="min-w-[700px]"><thead><tr>{fields.map(f=><th key={f}>{f}</th>)}</tr></thead>
      <tbody>{filtered.map(r=><tr key={r[0]}>{r.map((v,i)=><td key={i}>{v}</td>)}</tr>)}</tbody></ResponsiveTable></div>
  </AccessibleModal>
}

const baseColumns=["store_id","platform_order_no","msku","qty","unit_price","paid"];
const columns=[...baseColumns,"order_type","reason"];
export function BatchPanel(){
  const [text,update]=useState("");
  const [busy,setBusy]=useState(false);
  const [report,setReport]=useState<string[]>([]);
  const data=text.trim().split(/\r?\n/).filter(x=>x.trim()&&x.trim()!==columns.join(",")&&x.trim()!==baseColumns.join(",")).map(line=>{
    const fields=line.split(",").map(v=>v.trim());
    const [store_id,platform_order_no,msku,qty,unit_price,paid,kind,reason=""]=fields;
    const order_type=kind||"normal";
    const valid=[6,8].includes(fields.length)&&store_id&&platform_order_no&&msku&&/^\d+$/.test(qty)&&Number(qty)>0&&Number(qty)<=2147483647&&
      validOrderPrice(order_type,unit_price,reason)&&["true","false"].includes(paid);
    return {valid,payload:{store_id,platform_order_no,msku,order_type,reason,qty:Number(qty),unit_price:Number(unit_price),paid:paid==="true"}};
  });
  async function execute(){
    if(!confirm("确认向演示库导入 "+data.length+" 笔订单？已成功的单据会保留，重复平台单号自动跳过。"))return;
    setBusy(true);setReport([]);
    const lines:string[]=[];
    for(const {payload} of data){
      try{
        const r=await apiFetch<any>("/api/sales-ads/orders/import",{method:"POST",body:JSON.stringify(payload)});
        lines.push(payload.platform_order_no+" · "+r.order.order_no+(r.duplicate_skipped?" · 已跳过重复单":""));
      }catch(e){lines.push(payload.platform_order_no+" · "+String(e))}
    }
    setReport(lines);setBusy(false);
  }
  return <><Card>
    <CardHeader>CSV 订单导入 · 映射与逐行预检<p className="text-xs">本地演示订单 · 每行一笔，使用英文逗号分隔，不含字段内逗号。按店铺和平台订单号去重。</p></CardHeader>
    <p className="mb-2 text-sm text-slate-600">原 6 列模板仍可导入普通正价订单。赠品和补发的单价填 0，最后两列填写 gift 或 replacement 和原因。</p>
    <textarea className="w-full" rows={6} value={text} disabled={busy} onChange={e=>update(e.target.value)} placeholder={columns.join(",")}/>
    <div className="v-row"><Button variant="outline" disabled={busy} onClick={()=>update(columns.join(",")+"\nstore-amz-us,DEMO-BATCH-214,US-A100-BLK,1,29.99,true,normal,")}>载入演示 CSV</Button>
      <Button variant="outline" onClick={()=>exportCsv("orders.csv",columns,[])}>下载订单模板</Button>
      <input type="file" accept=".csv" aria-label="选择订单文件" disabled={busy} onChange={async e=>{
        const file=e.target.files?.[0];if(file)update(await file.text());
      }}/>
    </div>
    <div className="v-row">
      <Button disabled={busy||!data.length||data.some(r=>!r.valid)} onClick={()=>void execute()}>{busy?"导入中…":"确认导入"}</Button>
      已读取 {data.length} 笔 · 格式异常 {data.filter(r=>!r.valid).length} 笔
    </div>
    {data.map((r,i)=>!r.valid && <p key={i} className="text-sm text-rose-700">第 {i+1} 笔未通过，请核对列数、数量、单价、付款标志及特殊订单原因。</p>)}
    {report.map((line,i)=><p key={i}>{line}</p>)}
  </Card><Card><CardHeader>受控下载中心 · 本地文件</CardHeader>
    <div className="v-row"><Button variant="outline" onClick={()=>exportCsv("orders.csv",columns,[])}>订单导入模板</Button>
      <Button variant="outline" disabled={!report.length} onClick={()=>exportCsv("import-report.csv",["导入结果"],report.map(x=>[x]))}>本次导入结果</Button></div></Card></>
}
