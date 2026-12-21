import { useAgentStream } from "@/components/ai/AgentStream";
import {useEffect, useRef, useState} from "react";
import {ArrowRight, Check, ClipboardCopy, FileSpreadsheet, Search, Trash2} from "lucide-react";
import {apiFetch, type AIScenarioResponse} from "@/lib/api";
import {Badge, Button} from "@/components/ui/primitives";
import {AgentDialog} from "@/components/ai/AgentDialog";
import {useWorkspace} from "@/components/ui/WorkspaceContext";
import "./product-review.css";

type Value = number|string|number[]|null;
type Proof = {id:string; file:string; position:string; excerpt:string; trust:string; issue:string; value:Value; valid_until?:string};
type Field = {key:string; label:string; current:Value; candidate:Value; unit:string; state:string;
  editable:boolean; adoptable:boolean; issues:string[]; evidence:Proof[]};
export type ProductReport = {
  sku_code:string; sku_id:string; store_id?:string; links:string[]; letter:string;
  fields: Record<string, Field>;
  preview:{file:string;location:string;status:string;fields:string[];ignored:string[]}[];
};
type Sku = {id:string;sku_code:string;title:string;status:string};
type Mapping = {id:string;sku_code:string;store_code:string;store_id:string};
type RecordItem = {author:string;created:string;version:string;trace_id:string;before:Record<string,Value>;
  after:Record<string,Value>;proof?:Record<string,Proof>};
type Document = {name:string;kind:string;text?:string;data?:string;valid_until?:string};
type Correction = {value:string;proof:string};

const show=(value:Value,unit="")=>value==null?"—":(Array.isArray(value)?value.join(" × "):String(value))+" "+unit;
const historyLabels:Record<string,string>={material:"材质",box_cm:"单件包装尺寸 (cm)",product_cm:"实测尺寸 (cm)",net_weight_g:"净重 (g)",weight_g:"单件毛重 (g)"};
const post = (data:unknown)=>({method:"POST",body:JSON.stringify(data)});
const sources = {supplier:"供应商资料",measurement:"实物测量记录",packaging:"包装资料"};

async function encode(file:File) {
  if(file.size>1024*1024 || !/\.(csv|xlsx)$/i.test(file.name)) throw Error("请选择不超过 1 MB 的 CSV/XLSX，图片及扫描件请人工核对录入。");
  return new Promise<string>((resolve,reject)=>{
    const reader=new FileReader();
    reader.onload=()=>resolve(String(reader.result).split(",")[1]);
    reader.onerror=()=>reject(Error("文件读取失败，请重试"));
    reader.readAsDataURL(file);
  });
}

export function ProductReview({skus,rows,initial,close,reload,listing}:{
  skus:Sku[];rows:Mapping[];initial:{code:string;store?:string};close:()=>void;
  reload:()=>Promise<void>;listing:(code:string,id?:string)=>void;
}){
  const [code,setCode]=useState(initial.code);
  const [store,setStore]=useState(initial.store||"");
  const [saving,setSaving]=useState(false);
  const [dirty,setDirty]=useState(false);
  const sku=skus.find(s=>s.sku_code===code);
  const mappings=rows.filter(row=>row.sku_code===code);
  const stores=new Map(mappings.map(r=>[r.store_id,r.store_code]));
  const targets=mappings.filter(row=>!store||store===row.store_id);
  return <AgentDialog title="Agent 01 · 商品资料复核" scenario="product_enrichment" subtitle="演示数据 · 预览与调查均不会改动主档" dirty={dirty} locked={saving} onClose={close}>
    <div className="product-review">
      <div className="pr-pair">
        <label>内部 SKU<select aria-label="核对商品" value={code} disabled={saving} onChange={e=>{setCode(e.target.value);setStore("")}}>
          <option value="">请选择商品与变体</option>
          {skus.map(s=><option key={s.id} value={s.sku_code}>{s.sku_code} · {s.title}{s.status==="archived"?"（已归档）":""}</option>)}
        </select></label>
        <label>站点证据<select aria-label="核对站点" disabled={saving} value={store} onChange={e=>setStore(e.target.value)}>
          <option value="">全部授权站点</option>
          {Array.from(stores,([id,label])=><option key={id} value={id}>{label}</option>)}
        </select></label>
      </div>
      {!sku?<p>请按内部编码选择目标。同名商品不会自动合并。</p>:sku.status==="archived"?<p>此 SKU 已归档，无法采纳资料。</p>:
        <Review key={JSON.stringify([sku.id,store])} sku={sku} store={store} reload={reload} setSaving={setSaving} setDirty={setDirty}
          listing={targets.length?()=>listing(code,targets.length===1?targets[0].id:undefined):undefined}/>}
    </div>
  </AgentDialog>;
}

function Review({sku,store,listing,reload,setSaving,setDirty}:{sku:Sku;store:string;listing?:()=>void;setDirty:(value:boolean)=>void;
  reload:()=>Promise<void>;setSaving:(value:boolean)=>void}){
  const {user,go}=useWorkspace();
  const canEdit=user?.role==="admin"||user?.allowed_actions.some(a=>a==="listing"||a==="purchase");
  const [docs,setDocs]=useState<Document[]>([{kind:"supplier",name:"资料 1",text:""}]);
  const [result,setResult]=useState<AIScenarioResponse>();
  const stream = useAgentStream();
  const [busy,setBusy]=useState("");
  const [error,setError]=useState("");
  const [notice,setNotice]=useState("");
  const [selected,setSelected]=useState<string[]>([]);
  const [manual,setManual]=useState<Record<string,Correction>>({});
  const [history,setHistory]=useState<RecordItem[]>([]);
  const [revision,setRevision]=useState(0);
  const [reminders,setReminders]=useState<string[]>([]);
  const [filter,setFilter]=useState("全部");
  const seq=useRef(0);
  const path="/api/catalog/skus/"+sku.id+"/product-reviews";
  const report=result?.product_analysis;
  useEffect(()=>{
    setDirty(!!selected.length || !!Object.keys(manual).length || docs.some(d=>!!d.data || !!d.text?.trim()));
    return ()=>setDirty(false);
  },[docs,manual,selected,setDirty]);

  useEffect(()=>{
    let active=true;
    apiFetch<{items:RecordItem[]}>(path).then(r=>{if(active)setHistory(r.items)}).catch(e=>{if(active)setError(String(e))});
    return ()=>{active=false};
  },[path,revision]);
  useEffect(()=>()=>{seq.current++},[]);
  function reset(next=docs) {
    seq.current++;setBusy("");setDocs(next);setSelected([]);setManual({});setError("");setNotice("");setResult(undefined);setFilter("全部");
  }
  function patch(i:number,next:Partial<Document>){
    reset(docs.map((d,j)=>i===j?{...d,...next}:d));
  }
  async function attach(files:File[]){
    if(!files.length)return;
    const prev=docs.filter(d=>d.data||d.text?.trim());
    if(prev.length+files.length>4){setError("每次最多核对四份资料");return}
    reset();
    const id=seq.current;
    setBusy("读取表格");
    try{
      const additions=await Promise.all(files.map(async f=>({name:f.name,kind:"supplier",data:await encode(f)})));
      if(id===seq.current)reset([...prev,...additions]);
    }catch(e){if(id===seq.current)setError(String(e))}
    finally{if(id===seq.current)setBusy("")}
  }
  async function run(rules:boolean){
    reset();
    const id=seq.current;
    setBusy(rules?"正在预览":"正在核对证据");
    try{
      const next=await stream.run("product_enrichment",{sku_code:sku.sku_code,store_id:store||undefined,
        extra:{sources:docs.filter(d=>d.data||d.text?.trim()),rules}});
      if(id!==seq.current)return;
      if(next.product_analysis?.sku_id!==sku.id || (next.product_analysis.store_id||"")!==store)throw Error("目标或服务版本不一致，请重新核查");
      setResult(next);
    }catch(e){if(id===seq.current)setError(String(e))}
    finally{if(id===seq.current)setBusy("")}
  }
  async function save(){
    if(!report||!result)return;
    const changes=selected.map(k=>report.fields[k].label+" "+show(report.fields[k].current,report.fields[k].unit)+" → "+(manual[k]?.value||show(report.fields[k].candidate,report.fields[k].unit)));
    if(!window.confirm(["确认已核实原始凭证与实物，仅更新本地 "+sku.sku_code+" 主档？",...changes].join("\n")))return;
    const id=seq.current;
    setSaving(true);setBusy("保存中");setError("");
    try{
      const response=await apiFetch<{version:string}>(path,post({trace_id:result.trace_id,confirmed:true,fields:selected,
        manual:Object.fromEntries(selected.filter(k=>manual[k]).map(k=>[k,manual[k]]))}));
      if(seq.current!==id)return;
      reset();setReminders(report.links);setNotice("已更新 "+changes.join("、")+" · "+response.version);setRevision(v=>v+1);
      setDirty(false);
      await reload();
    }catch(e){if(seq.current===id)setError(String(e))}
    finally{if(seq.current===id)setBusy("");setSaving(false)}
  }
  const grouped=report?Object.values(report.fields):[];
  const visible=grouped.filter(f=>filter==="全部"||(filter==="可采纳"?f.adoptable:f.state===filter));
  return <>
    <fieldset disabled={busy==="保存中"} className="min-w-0 space-y-3">
      {docs.map((d,i)=><div className="pr-source" key={i}>
        <div className="pr-controls">
          <select aria-label={"来源类型 "+(i+1)} value={d.kind} onChange={e=>patch(i,{kind:e.target.value})}>
            {Object.entries(sources).map(([k,v])=><option key={k} value={k}>{v}</option>)}
          </select>
          {d.data?<b>{d.name}</b>:<input aria-label={"来源名称 "+(i+1)} value={d.name} maxLength={80} onChange={e=>patch(i,{name:e.target.value})}/>}
          <label>有效至<input aria-label={"资料有效至 "+(i+1)} type="date" value={d.valid_until||""} onChange={e=>patch(i,{valid_until:e.target.value||undefined})}/></label>
          <button type="button" aria-label={"移除资料 "+(i+1)} onClick={()=>reset(docs.filter((_,j)=>i!==j))}><Trash2 size={16}/></button>
        </div>
        {!d.data&&<textarea rows={3} maxLength={10000} aria-label={"商品资料 "+(i+1)} value={d.text}
          placeholder={"可留空，仅诊断主档。每行一个字段，或用分号分隔。\n例：实物 10×5×2 英寸；单件包装 28×15×7 cm；外箱 24 件；Material: Steel"}
          onChange={e=>patch(i,{text:e.target.value})}/>}
      </div>)}
      <div className="pr-actions">
        <Button variant="outline" disabled={docs.length>=4} onClick={()=>reset([...docs,{kind:"supplier",name:"资料 "+(docs.length+1),text:""}])}>＋ 添加来源</Button>
        <label className="pr-file"><FileSpreadsheet size={16}/> 导入 CSV / XLSX
          <input type="file" aria-label="导入规格表" multiple accept=".csv,.xlsx" onChange={e=>{void attach(Array.from(e.target.files||[]));e.target.value=""}}/>
        </label>
        <Button disabled={!!busy} variant="outline" onClick={()=>void run(true)}>预览匹配</Button>
        <Button disabled={!!busy} onClick={()=>void run(false)}><Search size={15}/>调查与比对</Button>
      </div>
      <details className="pr-note"><summary>支持的资料与填表示例</summary>
        <p>每份文字只描述一个变体。可填写「材质：钢」「净重 350 g」「单件包装 32×18×8 cm」。产品尺寸只在明确实测时采纳，普通供应商标称值仅供比对。</p>
        <p>CSV 表头示例<br/>SKU,Material,Product dimensions (in),Net weight (g),Carton qty<br/>SKU-A100,Steel,10x5x2,350,24</p>
        <p>按内部编码精确匹配。若分列填写，请分别标注产品、包装或外箱的长宽高和单位。请勿附加客户、联系人或采购成本信息。</p>
      </details>
      <p className="pr-note">表格须含 SKU 列和带单位的表头，每份限 1 MB、300 行。请只粘贴当前变体的资料，扫描件需人工核对录入。模型仅接收标准 SKU 编码、字段状态和证据编号。</p>
    </fieldset>
    {busy && (stream.preview ?? <p role="status">{busy}…</p>)}
    {notice&&<p role="status" className="pr-ok">{notice}</p>}
    {result&&report&&<>
      <section className="pr-overview">
        <b>{result.summary}</b>
        <p>{result.data_as_of} · {result.model_used} · {result.trace_id}</p>
        {result.recommendations.map((r,i)=><div key={i}>{r.priority} · {r.action} · {r.rationale}</div>)}
        <p>仅更新本地主档。箱规、报价、报关及认证只核对，不自动写入。</p>
        <details><summary>调查步骤与限制</summary>
          {result.graph_trace.map((t,i)=><p key={i}>{t.node} · {t.summary}</p>)}
          {result.limitations.map(t=><p key={t}>{t}</p>)}
        </details>
      </section>
      {!!report.preview.length&&<details open><summary>来源匹配 · {report.preview.length} 条</summary>
        <div className="max-h-36 overflow-y-auto">{report.preview.map((p,i)=><p key={i}>
          <b className={p.status==="匹配"?"text-teal-800":"text-amber-800"}>{p.status}</b> · {p.file} / {p.location} · {p.fields.join("、")}
          {!!p.ignored.length&&" · 未识别 "+p.ignored.join("、")}</p>)}</div>
      </details>}
      <div className="pr-actions"><b>字段依据</b>
        {["全部","可采纳","冲突","缺失","待核","过期"].map(label=><button key={label} aria-pressed={filter===label} onClick={()=>setFilter(label)}>{label}</button>)}
      </div>
      {!canEdit&&<p>当前岗位只读，可核对来源和复制补料清单。</p>}
      <div className="pr-fields">
        {visible.map(f=>{
          const k=f.key, edit=manual[k], picked=selected.includes(k);
          const canCorrect=canEdit&&f.editable&&!(k==="product_cm"&&f.current!=null);
          return <article key={k} data-field={k}>
            <div className="pr-line">
              <div><b>{f.label}</b> <Badge tone={f.state==="冲突"?"amber":f.adoptable?"emerald":"slate"}>{f.state}</Badge></div>
              <div className="pr-values"><span>主档 {show(f.current,f.unit)}</span><ArrowRight size={14}/><strong>候选 {show(f.candidate,f.unit)}</strong></div>
              {canCorrect&&<div className="pr-actions">
                {(f.adoptable||edit)&&<label><input type="checkbox" aria-label={"采纳"+f.label} checked={picked} disabled={!!busy}
                  onChange={()=>setSelected(picked?selected.filter(x=>x!==k):[...selected,k])}/> 采纳</label>}
                <button disabled={!!busy} onClick={()=>{
                  const next={...manual};
                  if(edit)delete next[k];else next[k]={value:"",proof:""};
                  setManual(next);setSelected(selected.filter(x=>x!==k));
                }}>{edit?"取消修订":"人工修订"}</button>
              </div>}
            </div>
            {!!f.issues.length&&<p className="text-amber-800">{f.issues.join(" · ")}</p>}
            {edit&&<div className="pr-pair">
              <label>{k==="material"?"复核材质":"复核值（含单位）"}<input aria-label={"修订"+f.label} value={edit.value} disabled={!!busy} maxLength={120}
                onChange={e=>setManual({...manual,[k]:{...edit,value:e.target.value}})}/></label>
              <label>实测单号或原始凭证位置<input aria-label={"凭证"+f.label} value={edit.proof} disabled={!!busy} maxLength={120}
                onChange={e=>setManual({...manual,[k]:{...edit,proof:e.target.value}})}/></label>
            </div>}
            <details open={f.state==="冲突"}><summary>追溯依据 · {f.evidence.length}</summary>
              {f.evidence.map(e=><p key={e.id}>[{e.id}] {e.file} / {e.position} · {e.trust} · {e.excerpt} → {show(e.value,f.unit)}
                {e.valid_until&&" 有效至 "+e.valid_until} {e.issue}</p>)}
            </details>
          </article>;
        })}
        {!visible.length&&<p>当前筛选无对应字段。</p>}
      </div>
      {canEdit&&<div className="pr-actions pr-save">
        <Button variant="outline" disabled={!!busy} onClick={()=>{setSelected([]);setManual({})}}>取消选择</Button>
        <Button disabled={!!busy||!selected.length||selected.some(k=>manual[k]&&(!manual[k].value.trim()||manual[k].proof.trim().length<4))} onClick={()=>void save()}>
          <Check size={15}/>确认更新 {selected.length} 项</Button>
      </div>}
      <details><summary>补料清单与中英文询问草案</summary>
        <p>{result.missing_items?.join("、")}</p>
        <textarea readOnly rows={6} aria-label="询问草案" value={report.letter}/>
        <Button variant="outline" onClick={()=>void navigator.clipboard.writeText(report.letter).then(()=>setNotice("已复制草案，未发送")).catch(()=>setError("请选中文字手动复制"))}><ClipboardCopy size={15}/>复制草案</Button>
      </details>
    </>}
    {(report?.links||reminders).map(line=><p className="pr-note" key={line}>{line}</p>)}
    {error&&<p role="alert" className="text-red-700">{error} <button disabled={!!busy} onClick={()=>void run(true)}>重新预览</button></p>}
    <div className="pr-actions"><b>变更历史 · {history.length}</b>
      <button onClick={()=>setRevision(v=>v+1)}>刷新记录</button>
      {listing&&<button disabled={!!busy} onClick={listing}>03 重新诊断 Listing ↗</button>}
      {user?.allowed_modules.includes("procurement")&&<button disabled={!!busy} onClick={()=>go("procurement",undefined,sku.sku_code)}>02 供应商评估 / 12 补货复算 ↗</button>}
    </div>
    {history.map(h=><details key={h.version}><summary>{h.created.slice(0,16)} · {h.author} · {h.version.slice(0,11)}</summary>
      <p>{h.trace_id}</p>{Object.entries(h.after).map(([k,v])=><p key={k}>{historyLabels[k]||k} · {show(h.before[k])} → {show(v)}
        {h.proof&&" · "+[h.proof[k].id,h.proof[k].file,h.proof[k].position,h.proof[k].excerpt].filter(Boolean).join(" / ")}</p>)}
    </details>)}
  </>;
}
