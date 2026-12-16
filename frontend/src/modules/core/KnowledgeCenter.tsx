import { useEffect, useRef, useState } from "react";
import { Activity, ArrowLeft, BookOpen, FileText, Files, FolderArchive, RefreshCw, Search, UploadCloud } from "lucide-react";
import { apiFetch } from "@/lib/api";
import { AccessibleModal, Badge, Button } from "@/components/ui/primitives";
import "./knowledge.css";

const base = "/api/ai/knowledge";
const docs = base + "/documents";
const labels: Record<string,string> = {
  milvus: "BGE · Milvus", local: "本地检索", fallback: "本地降级检索", pending: "向量检索尚未就绪",
};
type RetrievalHealth = {
  backend: string; ready: boolean; probe_stale: boolean; requests: number; fallback_rate: number;
  read_timeouts: number; queue_timeouts: number; p95_ms: number; retry_in_seconds: number;
};

function RetrievalStatus({refreshKey}:{refreshKey:unknown}) {
  const [health, setHealth] = useState<RetrievalHealth>();
  const [offline, setOffline] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const next = await apiFetch<RetrievalHealth>("/api/health/rag", {signal:controller.signal});
        if (!controller.signal.aborted) {
          setHealth(next);
          setOffline(false);
        }
      } catch {
        if (!controller.signal.aborted) setOffline(true);
      } finally {
        if (!controller.signal.aborted) timer = setTimeout(poll, 15000);
      }
    }
    void poll();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [refreshKey]);
  if (offline) return <div className="kb-health warn" role="status">暂时无法读取检索状态</div>;
  if (!health) return null;
  const status = health.probe_stale ? "检索探测已超时"
    : health.backend === "milvus" && !health.ready ? "手册向量检索异常" : labels[health.backend];
  return <div className={health.ready ? "kb-health" : "kb-health warn"} aria-label="检索运行状态">
    <strong role="status"><Activity size={15} aria-hidden/>{status}</strong>
    {health.retry_in_seconds > 0 && <span>等待自动重连</span>}
    <span>本进程检索 {health.requests} 次</span>
    <span>降级率 {(100 * health.fallback_rate).toFixed(1)}%</span>
    <span title="最近 1024 次检索的第 95 百分位耗时">P95 {health.requests ? Math.round(health.p95_ms) + " ms" : "—"}</span>
    <span>排队超时 {health.queue_timeouts} 次</span>
    <span>读取超时 {health.read_timeouts} 次</span>
  </div>;
}
type DocumentRow = {
  id: string; title: string; filename: string; active: number; revision: number; archived: boolean;
  builtin: boolean; roles: string[]; chunks: number; updated: string | null; index: string;
};
type Catalog = {
  can_manage: boolean; roles: Record<string,string>; items: DocumentRow[]; backend: string; vector_enabled: boolean;
};
type Detail = {
  text: string | null;
  chunks: {id:string; heading:string; content:string}[];
  versions: {number:number; author:string; created:string; filename:string; chunks:number}[];
};
type Results = {
  rag_backend: string; retrieval_mode:string; partial_fallback?: boolean;
  hits: {chunk_id:string; source_file:string; heading:string; snippet:string; bm25_score:number; vector_score:number}[];
};
type Task = "create"|"upload"|"preview"|"access"|"archive"|"restore"|"activate"|"reindex";
const actions:Record<Task,string> = {
  create:"上传文档", upload:"上传新版", preview:"查看切片", access:"可见岗位", archive:"归档",
  restore:"恢复文档", activate:"切换版本", reindex:"重建向量",
};
const date = (s:string) => new Date(s).toLocaleString("zh-CN", {year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit"});
const message = (e:unknown) => e instanceof Error ? e.message : "操作未完成，请重试";
const audience = (roles:string[], names:Catalog["roles"]) =>
  roles.includes("*") ? "全部岗位" : roles.map(r=>names[r] ?? r).join("、") || "已授权岗位";

export function KnowledgeCenter({initialQuery}:{initialQuery:string}) {
  const [data,setData] = useState<Catalog>();
  const [dialog,setDialog] = useState<{task:Task; doc?:DocumentRow}>();
  const [archived,setArchived] = useState(false);
  const [filter,setFilter] = useState("");
  const [query,setQuery] = useState(initialQuery);
  const [results,setResults] = useState<Results>();
  const [notice,setNotice] = useState("");
  const [error,setError] = useState("");
  const [busy,setBusy] = useState(false);
  const request = useRef(0);

  async function refresh() {
    const seq = ++request.current;
    setResults(undefined); setBusy(false); setError("");
    try {
      const next = await apiFetch<Catalog>(docs);
      if (seq===request.current) setData(next);
    } catch(e) {
      if (seq===request.current) {
        setData(undefined);
        setError(message(e)==="Not Found" ? "当前 ERP 后端尚未加载知识库管理接口。更新服务后请刷新。" : message(e));
      }
    }
  }

  async function search(text:string) {
    const value = text.trim();
    if (!value) return;
    const seq = ++request.current;
    setQuery(value); setBusy(true); setNotice(""); setError(""); setResults(undefined);
    try {
      const result = await apiFetch<Results>(base + "/search?top_k=6&q=" + encodeURIComponent(value));
      if (seq===request.current) setResults(result);
    } catch(e) {
      if (seq===request.current) setError(message(e));
    } finally {
      if (seq===request.current) setBusy(false);
    }
  }

  useEffect(()=>{
    let mounted = true;
    void refresh().then(()=>{if (mounted && initialQuery) void search(initialQuery)});
    return ()=>{mounted=false; request.current++};
  },[initialQuery]);

  const active = data?.items.filter(d=>!d.archived) ?? [];
  const count = active.reduce((n,d)=>n+d.chunks,0);
  const items = data?.items.filter(d=>d.archived===archived &&
    (d.title+" "+d.filename).toLowerCase().includes(filter.trim().toLowerCase())) ?? [];
  const manage = data?.can_manage;
  return <section className="v-card kb" aria-label="知识库管理中心">
    <div className="kb-top">
      <div>
        <h2>知识库管理中心</h2>
        <div className="kb-meta">演示数据　{active.length} 份已发布文档 · {count} 个切片
          {results && <span>本次使用{labels[results.rag_backend]}{results.partial_fallback && " · 部分降级"}</span>}
        </div>
      </div>
      <div className="kb-controls">
        <Button variant="outline" onClick={()=>void refresh()} aria-label="刷新文档"><RefreshCw size={15}/></Button>
        {manage && <Button onClick={()=>setDialog({task:"create"})}><UploadCloud size={16}/>上传文档</Button>}
      </div>
    </div>
    {data && <RetrievalStatus refreshKey={results ?? data}/>}
    <div className="kb-finder">
      <form onSubmit={e=>{e.preventDefault();void search(query)}}>
        <Search size={18}/>
        <input value={query} maxLength={1000} aria-label="检索知识库" placeholder="搜索业务术语、操作流程或文档正文"
          onChange={e=>setQuery(e.target.value)} disabled={busy}/>
        <Button type="submit" disabled={busy||!query.trim()}>{busy?"检索中…":"检索知识库"}</Button>
      </form>
      <div className="kb-tips">试试
        {["FNSKU","可用库存","贡献利润","采购审批","退货流程"].map(t=>
          <button key={t} disabled={busy} onClick={()=>void search(t)}>{t}</button>)}
      </div>
    </div>
    {error && <p role="alert" className="kb-error">{error}</p>}
    {notice && <p role="status" className="kb-ok">{notice}</p>}
    {busy && <p role="status" className="kb-empty">正在查找可见文档，首次检索需要加载本地模型…</p>}
    {!busy && results && <>
      <div className="kb-toolbar">
        <Button variant="outline" size="sm" onClick={()=>{setResults(undefined);setQuery("")}}><ArrowLeft size={14}/>返回文档</Button>
        <span>{results.hits.length} 条结果 · {results.retrieval_mode==="glossary"?"术语精确匹配":"混合检索"}</span>
      </div>
      {results.hits.length===0 && <div className="kb-empty">当前岗位可见的文档中没有足够依据，试试其他关键词。</div>}
      {results.hits.map(hit=><article className="kb-hit" key={hit.chunk_id}>
        <b>{hit.heading}</b>
        <p>{hit.snippet}</p>
        <small>{hit.source_file} · {hit.chunk_id.split("#").at(-1)}　 BM25 {hit.bm25_score} · 向量 {hit.vector_score}</small>
      </article>)}
    </>}
    {!busy && !results && data && <>
      <div className="kb-toolbar">
        <div className="kb-switch">
          <button aria-pressed={!archived} onClick={()=>setArchived(false)}><Files size={15}/>已发布 {active.length}</button>
          {manage && <button aria-pressed={archived} onClick={()=>setArchived(true)}><FolderArchive size={15}/>已归档 {data.items.length-active.length}</button>}
        </div>
        <input aria-label="筛选文档" placeholder="筛选标题或文件名" value={filter} onChange={e=>setFilter(e.target.value)}/>
      </div>
      <div className="kb-list">
        <div className="kb-line kb-labels"><span>文档名称</span><span>版本 / 切片</span><span>可见范围</span><span>更新记录</span><span>操作</span></div>
        {items.map(doc=><div key={doc.id} className="kb-line">
          <div className="kb-name">
            <span className={doc.builtin?"is-manual":""}>{doc.builtin?<BookOpen size={19}/>:<FileText size={19}/>}</span>
            <div><button onClick={()=>setDialog({task:"preview",doc})}>{doc.title}</button>
              <small>{doc.filename}</small></div>
          </div>
          <div><b>{doc.builtin?"内置":"V"+doc.active}</b><small>{doc.chunks} 个切片</small></div>
          <div>{audience(doc.roles,data.roles)}</div>
          <div>{doc.updated ? <>{date(doc.updated)}<small>{labels[doc.index]}</small></> : "随系统发布"}</div>
          <div className="kb-links">
            <button onClick={()=>setDialog({task:"preview",doc})}>{manage&&!doc.builtin?"版本与切片":"查看切片"}</button>
            {manage && !doc.builtin && (doc.archived ?
              <button onClick={()=>setDialog({task:"restore",doc})}>恢复文档</button> :
              <button onClick={()=>setDialog({task:"upload",doc})}>上传新版</button>)}
          </div>
        </div>)}
        {!items.length && <div className="kb-empty">{filter?"没有匹配的文档":archived?"暂无归档文档":"暂无可见文档"}</div>}
      </div>
      <div className="kb-foot">{manage?"点击文档名可查看切片、调整岗位或归档。内置手册只读。":"仅展示当前岗位有权查阅的已发布文档。"}</div>
    </>}
    {dialog && data && <DocumentDialog {...dialog} data={data} close={()=>setDialog(undefined)}
      saved={(msg,row)=>{setNotice(msg);setDialog(undefined);setFilter("");setArchived(row.archived);void refresh()}}/>}
  </section>;
}

function DocumentDialog({task, doc, data, close, saved}:{
  task:Task;doc?:DocumentRow;data:Catalog;close:()=>void;saved:(message:string,row:DocumentRow)=>void;
}) {
  const [mode,setMode] = useState(task);
  const [file,setFile] = useState<File>();
  const [title,setTitle] = useState(doc?.title ?? "");
  const [roles,setRoles] = useState(doc?.roles ?? ["admin"]);
  const [version,setVersion] = useState(doc?.active ?? 1);
  const [detail,setDetail] = useState<Detail>();
  const [error,setError] = useState("");
  const [busy,setBusy] = useState(false);
  const [term,setTerm] = useState("");
  const [original,setOriginal] = useState(false);
  const upload = mode==="create" || mode==="upload";
  const preview = mode==="preview";
  const canEdit = doc && !doc.builtin && !doc.archived && data.can_manage;
  const hasScope = mode==="create" || mode==="access";
  const pieces = detail?.chunks.filter(c=>(c.heading+c.content).toLowerCase().includes(term.trim().toLowerCase()));

  useEffect(()=>{
    if (!doc || !preview) return;
    let mounted = true;
    setDetail(undefined);setError("");setTerm("");
    apiFetch<Detail>(docs+"/"+encodeURIComponent(doc.id)+"?version="+version)
      .then(d=>{if(mounted)setDetail(d)}).catch(e=>{if(mounted)setError(message(e))});
    return ()=>{mounted=false};
  },[doc,preview,version]);

  function selectFile(f?:File) {
    if (!f || busy) return;
    if (!/\.(md|txt|docx|pdf)$/i.test(f.name) || f.size===0 || f.size>5*1024*1024) {
      setFile(undefined);setError("请选择 5 MB 内的非空 MD、TXT、DOCX 或 PDF。");return;
    }
    setFile(f);setError("");
    if (!doc && !title.trim()) setTitle(f.name.replace(/\.[^.]+$/,"").slice(0,80));
  }

  async function submit() {
    setError("");setBusy(true);
    try {
      let row:DocumentRow;
      if (upload) {
        if (!file) return;
        const body = new FormData();
        body.append("file",file);body.append("title",title.trim());
        roles.forEach(r=>body.append("roles",r));
        if (doc) {body.append("doc_id",doc.id);body.append("revision",String(doc.revision))}
        row = await apiFetch<DocumentRow>(docs,{method:"POST",body});
      } else {
        row = await apiFetch<DocumentRow>(docs+"/"+doc!.id,{method:"PATCH",
          body:JSON.stringify({action:mode,revision:doc!.revision,roles,version})});
      }
      saved("《"+row.title+"》"+(row.archived?"已归档":mode==="access"?"可见岗位已更新":"已发布 V"+row.active+" · "+row.chunks+" 个切片"),row);
    } catch(e) {setError(message(e))}
    finally {setBusy(false)}
  }

  const selected = detail?.versions.find(v=>v.number===version);
  return <AccessibleModal title={preview?title:actions[mode]} size={preview?"wide":"standard"}
    subtitle={preview?(doc?.builtin?"内置手册 · 只读":audience(roles,data.roles)):doc?.title??"文档仅在本地解析，发布后可检索"}
    onClose={()=>{if(!busy)close()}} dismissible={!busy} footer={
      preview ? <div className="kb-actions">
        {canEdit && <>
          <Button size="sm" variant="outline" onClick={()=>setMode("access")}>可见岗位</Button>
          {data.vector_enabled && <Button size="sm" variant="outline" onClick={()=>setMode("reindex")}>重建向量</Button>}
          <Button size="sm" variant="outline" onClick={()=>setMode("archive")}>归档</Button>
          {version!==doc.active && detail && <Button size="sm" onClick={()=>setMode("activate")}>切换到 V{version}</Button>}
        </>}
        <Button size="sm" variant="outline" onClick={close}>关闭</Button>
      </div> : <>
        <Button variant="outline" disabled={busy} onClick={close}>取消</Button>
        <Button variant={mode==="archive"?"danger":"primary"} onClick={()=>void submit()}
          disabled={busy || (upload && (!file||!title.trim())) || (hasScope&&!roles.length)}>
          {busy?"处理中…":upload?"确认发布":mode==="access"?"保存岗位":"确认"+actions[mode]}
        </Button>
      </>
    }>
    <div className="kb-form">
      {upload && <>
        <label className="kb-drop" onDragOver={e=>e.preventDefault()} onDrop={e=>{e.preventDefault();selectFile(e.dataTransfer.files[0])}}>
          <UploadCloud size={28}/>
          <b>{file ? file.name : "选择或拖入文档"}</b>
          <small>MD、TXT、DOCX、文字版 PDF · 最多 5 MB，正文不超过 5 万字</small>
          <input type="file" aria-label="选择文件" disabled={busy} accept=".md,.txt,.pdf,.docx"
            onChange={e=>selectFile(e.target.files?.[0])}/>
        </label>
        {mode==="create" && <label>文档标题<input value={title} maxLength={80} disabled={busy}
          placeholder="例：海外仓签收操作指南" onChange={e=>setTitle(e.target.value)}/></label>}
        {mode==="upload" && <p>将发布新版本，保留历史记录和当前可见范围。向量写入失败时，当前版本保持不变。</p>}
      </>}
      {hasScope && <fieldset disabled={busy}>
        <legend>可见岗位 · 管理员始终可见</legend>
        <div className="kb-roles">{[["*","全部岗位"],...Object.entries(data.roles)].map(([id,name])=>
          <button type="button" key={id} aria-pressed={roles.includes(id)} onClick={()=>
            setRoles(old=>old.includes(id)?old.filter(r=>r!==id):id==="*"?["*"]:[...old.filter(r=>r!=="*"),id])}>{name}</button>)}</div>
        {!roles.length && <small>请至少选择一个岗位</small>}
      </fieldset>}
      {mode==="archive" && <p>归档后，所有岗位的搜索和 Copilot 都不再引用该文档。管理员可在「已归档」恢复。</p>}
      {mode==="restore" && <p>恢复后，V{doc?.active} 将对{audience(roles,data.roles)}重新开放。</p>}
      {mode==="activate" && <p>将当前版本切换到 V{version}。其他版本保留，可见岗位维持不变。</p>}
      {mode==="reindex" && <p>重新生成当前已发布版本 V{doc?.active} 的向量，不修改正文或版本号。</p>}
      {busy && <p role="status">{upload||mode==="reindex" ? data.vector_enabled?"正在解析、切片并生成本地向量，请稍候…":"正在建立本地检索索引…":"正在保存…"}</p>}
      {preview && !detail && !error && <p role="status">读取文档中…</p>}
      {preview && detail && <>
        <div className="kb-version">
          {detail.versions.length>0 && <select aria-label="历史版本" value={version} onChange={e=>setVersion(Number(e.target.value))}>
            {detail.versions.map(v=><option key={v.number} value={v.number}>V{v.number}{doc?.active===v.number?" · 当前版本":" · 历史版本"}</option>)}
          </select>}
          {!original && <input aria-label="在文档内查找" placeholder="在文档内查找" value={term} onChange={e=>setTerm(e.target.value)}/>}
          {detail.text && <Button size="sm" variant="outline" onClick={()=>setOriginal(v=>!v)}>{original?"查看切片":"查看原文"}</Button>}
        </div>
        <small>{selected && [selected.filename,selected.author,date(selected.created)].join(" · ")}　{original?"提取的正文":pieces?.length+" / "+detail.chunks.length+" 个切片"}</small>
        <div className="kb-pieces">{original ? <article className="kb-hit"><p>{detail.text}</p></article> : pieces?.map(c=><article className="kb-hit" key={c.id}>
          <Badge tone="indigo">{c.id.split("#").at(-1)}</Badge> <b>{c.heading}</b><p>{c.content}</p>
        </article>)}</div>
      </>}
      {error && <p role="alert" className="kb-error">{error}</p>}
    </div>
  </AccessibleModal>;
}
