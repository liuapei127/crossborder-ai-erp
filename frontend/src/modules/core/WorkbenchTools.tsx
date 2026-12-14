import { useState } from "react";
import { apiFetch, exportCsv } from "@/lib/api";
import { AccessibleModal, Button, Card, CardHeader } from "@/components/ui/primitives";
import { packs, points } from "./reviewIndex";

export function IndexDialog({type,close}:{type:"packs"|"points";close:()=>void}){
  const [query,setQuery]=useState("");
  const entries=type==="packs"?packs:points;
  const fields=type==="packs"?["编号","需求","关联场景"]:["编号","业务域","功能","AI 辅助","人工复核","关联需求"];
  const filtered=entries.filter(r=>r.join(" ").toLowerCase().includes(query.trim().toLowerCase()));
  return <AccessibleModal maxWidth="max-w-6xl" title={type==="packs"?"28 个 AI 需求包 · 评审索引":"13 个业务域 · 123 项功能核对表"}
    subtitle="V2.14 原型需求清单，实测结果见人工测试中心。" onClose={close}>
    <div className="v-row"><input value={query} onChange={e=>setQuery(e.target.value)} placeholder="搜索编号、功能或模块"/>
      {filtered.length} 项 <Button onClick={()=>exportCsv(type+".csv",fields,filtered)}>下载核对表</Button></div>
    <div className="overflow-auto"><table className="min-w-[700px]"><thead><tr>{fields.map(f=><th key={f}>{f}</th>)}</tr></thead>
      <tbody>{filtered.map(r=><tr key={r[0]}>{r.map((v,i)=><td key={i}>{v}</td>)}</tr>)}</tbody></table></div>
  </AccessibleModal>
}

const columns=["store_id","platform_order_no","msku","qty","unit_price","paid"];
export function BatchPanel(){
  const [text,update]=useState("");
  const [busy,setBusy]=useState(false);
  const [report,setReport]=useState<string[]>([]);
  const data=text.trim().split(/\r?\n/).filter(x=>x.trim()&&x.trim()!==columns.join(",")).map(line=>{
    const fields=line.split(",").map(v=>v.trim());
    const [store_id,platform_order_no,msku,qty,unit_price,paid]=fields;
    const valid=fields.length===6&&store_id&&platform_order_no&&msku&&/^\d+$/.test(qty)&&Number(qty)>0&&
      /^\d+(\.\d{1,2})?$/.test(unit_price)&&Number(unit_price)>0&&["true","false"].includes(paid);
    return {valid,payload:{store_id,platform_order_no,msku,qty:Number(qty),unit_price:Number(unit_price),paid:paid==="true"}};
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
    <textarea className="w-full" rows={6} value={text} disabled={busy} onChange={e=>update(e.target.value)} placeholder={columns.join(",")}/>
    <div className="v-row"><Button variant="outline" disabled={busy} onClick={()=>update(columns.join(",")+"\nstore-amz-us,DEMO-BATCH-214,US-A100-BLK,1,29.99,true")}>载入演示 CSV</Button>
      <Button variant="outline" onClick={()=>exportCsv("orders.csv",columns,[])}>下载订单模板</Button>
      <input type="file" accept=".csv" aria-label="选择订单文件" disabled={busy} onChange={async e=>{
        const file=e.target.files?.[0];if(file)update(await file.text());
      }}/>
    </div>
    <div className="v-row">
      <Button disabled={busy||!data.length||data.some(r=>!r.valid)} onClick={()=>void execute()}>{busy?"导入中…":"确认导入"}</Button>
      已读取 {data.length} 笔 · 格式异常 {data.filter(r=>!r.valid).length} 笔
    </div>
    {report.map((line,i)=><p key={i}>{line}</p>)}
  </Card><Card><CardHeader>受控下载中心 · 本地文件</CardHeader>
    <div className="v-row"><Button variant="outline" onClick={()=>exportCsv("orders.csv",columns,[])}>订单导入模板</Button>
      <Button variant="outline" disabled={!report.length} onClick={()=>exportCsv("import-report.csv",["导入结果"],report.map(x=>[x]))}>本次导入结果</Button></div></Card></>
}
