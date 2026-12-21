import {useEffect, useState} from 'react';
import {Check, Sparkles, Upload, Undo2, PackageCheck} from 'lucide-react';
import {apiFetch} from '@/lib/api';
import {Button} from '@/components/ui/primitives';
import {ProductThumb} from './ProductThumb';

type Listing = {id:string;store_id:string;store_code:string;msku:string;version_label:string};
type Asset = {id:number;kind:string;thumb:string;author:string;own:boolean;created:string;
  reviewer?:string;reason?:string;state:'pending'|'approved'|'rejected'};
type Gallery = {rights:{upload:boolean;edit:boolean;review:boolean}; items:Asset[];
  releases:{listing:string;version:string;artwork:number}[]};

export function Media({sku, listings, stores}:{sku:{id:string;sku_code:string;title:string}; listings:Listing[]; stores:{id:string;store_code:string}[]}) {
  const [store,setStore]=useState(listings[0]?.store_id ?? stores[0]?.id);
  return <section className="space-y-4 py-4">
    <div className="flex flex-wrap items-center gap-3">
      <ProductThumb code={sku.sku_code} size={72}/><strong>{sku.title}</strong>
      <select aria-label="素材店铺" value={store} onChange={e=>setStore(e.target.value)}>
        {stores.map(s=><option key={s.id} value={s.id}>{s.store_code}</option>)}
      </select>
    </div>
    {store ? <GalleryPanel key={store} path={`/api/catalog/skus/${sku.id}/media/${store}`} rows={listings.filter(l=>l.store_id===store)}/> : '暂无授权店铺'}
  </section>
}

function GalleryPanel({path,rows}:{path:string;rows:Listing[]}) {
  const [data,setData]=useState<Gallery>();
  const [kind,setKind]=useState('原图');
  const [file,setFile]=useState<File>();
  const [square,setSquare]=useState(false);
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState('');
  const [brief,setBrief]=useState('');
  const [preview,setPreview]=useState('');
  const [serial,setSerial]=useState(0);
  const [listing,setListing]=useState(rows[0]?.id);
  const row=rows.find(l=>l.id===listing);
  const release=data?.releases.find(r=>r.listing===listing);
  async function run(fn:()=>Promise<void>){
    setError('');setBusy(true);
    try {await fn()} catch(e){setError(e instanceof Error?e.message:'操作失败')} finally{setBusy(false)}
  }
  async function load(){setData(await apiFetch<Gallery>(path))}
  useEffect(()=>{void run(load)},[path]);
  function upload(){void run(async()=>{
    if(!file)return;
    const form=new FormData();form.append('file',file);
    await apiFetch(`${path}?kind=${encodeURIComponent(kind)}&square=${square}`,{method:'POST',body:form});
    setFile(undefined);setSerial(n=>n+1);await load();
  })}
  function decide(id:number,action:string){
    const reason=action==='reject'?window.prompt('退回原因（必填，最多 200 字）'):'';
    if(reason===null)return;
    void run(async()=>{
      await apiFetch(`${path}/${id}`,{method:'POST',body:JSON.stringify({action,reason,listing:row?.id,version:row?.version_label})});
      await load();
    });
  }
  const rights=data?.rights;
  return <div className="space-y-4 text-sm" aria-busy={busy}>
    {(rights?.edit||rights?.upload)&&<div className="flex flex-wrap items-center gap-3">
      <select aria-label="图片类型" value={kind} onChange={e=>setKind(e.target.value)}>
        {(rights.edit?['原图','主图','场景图','细节图','尺寸图','包装图']:['原图']).map(k=><option key={k}>{k}</option>)}
      </select>
      <input key={serial} aria-label="选择图片" className="max-w-full" type="file" accept="image/png,image/jpeg,image/webp" onChange={e=>setFile(e.target.files?.[0])}/>
      {rights.edit&&<label><input type="checkbox" checked={square} onChange={e=>setSquare(e.target.checked)}/> 白底补边 1600 × 1600</label>}
      <Button disabled={!file||busy} onClick={upload}><Upload size={15}/>上传送审</Button>
      {rights.edit&&<Button variant="outline" disabled={busy} onClick={()=>{
        if(window.confirm('将商品标题提交给已配置的模型生成拍摄建议，不发送图片。继续？'))void run(async()=>{
          const res=await apiFetch<{text:string;model:string}>(path+'/brief',{method:'POST'});
          setBrief(`${res.model.includes('fallback')?'规则建议':'AI 制图建议'}：${res.text}`);
        })
      }}><Sparkles size={15}/>AI 制图建议</Button>}
    </div>}
    {brief&&<p className="whitespace-pre-wrap">{brief}</p>}
    {data&&<div className="flex flex-wrap items-center gap-3 border-y py-3">
      <b>上架准备</b>{row?<><select aria-label="目标 Listing" value={listing} onChange={e=>setListing(e.target.value)}>
        {rows.map(l=><option key={l.id} value={l.id}>{l.msku} · {l.version_label}</option>)}
      </select>{release?`主图 #${release.artwork} · ${release.version===row.version_label?'已准备':'文案已变更，需重新准备'}`:'未选择已审核主图'}</>:'当前店铺暂无 Listing'}
      <span className="text-slate-500">仅本地记录，不发布到平台</span>
    </div>}
    {error&&<p role="alert" className="text-rose-700">{error} <button onClick={()=>void run(load)}>刷新</button></p>}
    {busy&&<p role="status">处理中…</p>}
    {preview&&<div><button onClick={()=>setPreview('')}>关闭大图</button><img className="max-h-[55vh] max-w-full object-contain" alt="素材大图" src={preview}/><a download="product.jpg" href={preview}>下载图片</a></div>}
    {data&&!data.items.length&&<p>暂无送审素材。演示配图不参与审核。</p>}
    <div className="grid gap-4" style={{gridTemplateColumns:'repeat(auto-fill,minmax(min(210px,100%),1fr))'}}>
      {data?.items.map(a=><article key={a.id} className="space-y-2 rounded-lg border p-3">
        <button disabled={busy} aria-label={`预览素材 ${a.id}`} onClick={()=>void run(async()=>setPreview((await apiFetch<{image:string}>(`${path}/${a.id}`)).image))}>
          <img className="h-36 w-full object-contain" src={a.thumb} alt={a.kind}/>
        </button>
        <p><b>#{a.id} {a.kind}</b> · {{pending:'待审核',approved:'已通过',rejected:'已退回'}[a.state]}</p>
        <p className="text-xs text-slate-500">{a.author} · {a.created} UTC</p>
        {a.reviewer&&<p className="break-all">审核：{a.reviewer} {a.reason}</p>}
        {a.state==='pending'&&rights?.review&&(a.own?'需其他账号审核':<div className="flex gap-2">
          <Button disabled={busy} onClick={()=>decide(a.id,'approve')}><Check size={15}/>通过</Button>
          <Button disabled={busy} variant="outline" onClick={()=>decide(a.id,'reject')}><Undo2 size={15}/>退回</Button></div>)}
        {rights?.edit&&row&&a.state==='approved'&&a.kind==='主图'&&<Button disabled={busy} onClick={()=>decide(a.id,'prepare')}><PackageCheck size={15}/>用作上架主图</Button>}
      </article>)}
    </div>
  </div>
}
