import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  ArrowRight, PanelLeft, RotateCcw, Search, Sparkles,
} from "lucide-react";
import { BOSS_AGENT_KEYS, apiFetch, type DemoUser, type NavModuleKey, type UserProfile } from "@/lib/api";
import { AccessibleModal } from "@/components/ui/primitives";
import { WorkspaceContext } from "@/components/ui/WorkspaceContext";
import "@/components/ui/prototype.css";
import "@/components/ui/workspace.css";
import "./shell.css";
import "@/components/ui/operations.css";

export type NavKey = NavModuleKey;
const sections: { title: string; items: [NavKey, string, ReactNode][] }[] = [
  { title: "经营管理", items: [
    ["dashboard", "经营驾驶舱", <><rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/></>], ["catalog", "商品中心", <><path d="M4 7.5 12 3l8 4.5v9L12 21l-8-4.5z"/><path d="m4 7.5 8 4.5 8-4.5M12 12v9"/></>],
    ["procurement", "采购供应链", <><path d="M4 7h16M4 12h16M4 17h10"/><path d="m17 15 3 2-3 2"/></>], ["sales", "销售中心", <><path d="M5 4h14v17H5z"/><path d="M8 8h8M8 12h8M8 16h5"/></>], ["ads", "广告中心", <><circle cx="12" cy="12" r="8.5"/><circle cx="12" cy="12" r="4.5"/><path d="m12 12 6-6"/></>],
  ] },
  { title: "履约与财务", items: [
    ["inventory", "库存仓储", <><path d="M3 8 12 3l9 5v11l-9 3-9-3z"/><path d="M3 8l9 5 9-5M12 13v9"/></>], ["logistics", "物流履约", <><path d="M3 6h11v11H3zM14 10h4l3 3v4h-7z"/><circle cx="7" cy="19" r="1.5"/><circle cx="18" cy="19" r="1.5"/></>],
    ["finance", "财务中心", <><path d="M12 2v20M17 6.5c0-1.5-1.8-2.5-5-2.5S7 5 7 6.5 8.8 9 12 9s5 1 5 2.5S15.2 14 12 14s-5 1-5 2.5S8.8 19 12 19s5-1 5-2.5"/></>], ["rma", "售后中心", <><path d="M4 12a8 8 0 1 0 2.3-5.6L4 8.5"/><path d="M4 4v4.5h4.5M12 8v4l3 2"/></>],
  ] },
  { title: "智能协作", items: [["ai_workbench", "AI 工作台", <><path d="m12 3 1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z"/><path d="m19 15 .9 2.1L22 18l-2.1.9L19 21l-.9-2.1L16 18l2.1-.9z"/></>], ["system", "系统管理", <><path d="M12 3 3 7v5q0 6 9 10 9-4 9-10V7zM8 12l3 3 5-6"/></>]] },
];

type Navigate = (key: NavKey, tab?: string, ref?: string) => void;
interface AppShellProps {
  activeNav: NavKey;
  onSelectNav: (key: NavKey) => void;
  onNavigate: Navigate;
  users: DemoUser[];
  currentUserId: string;
  profile: UserProfile | null;
  onChangeUser: (userId: string) => void;
  onLogout: () => void;
  onOpenTodos: () => void;
  unreadTodoCount: number;
  qwenStatus: { qwen_enabled: boolean; llm_model: string; rag_chunks: number; demo_reset_allowed: boolean };
  onOpenCopilot: () => void;
  onResetDemo: () => void;
  children: ReactNode;
}

type Hit = { label: string; key: NavKey; tab?: string; ref?: string };

function GlobalSearch({ profile, close, navigate }: { profile: UserProfile; close: () => void; navigate: Navigate }) {
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<Hit[]>([]);
  const [error, setError] = useState("");
  const q = query.trim().toLowerCase();
  const modules: Hit[] = sections.flatMap(s => s.items)
    .filter(([key, label]) => profile.allowed_modules.includes(key) && label.toLowerCase().includes(q))
    .map(([key, label]) => ({ label, key }));

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    const load = async () => {
      const lists: Promise<Hit[]>[] = [];
      if (profile.allowed_modules.includes("catalog")) {
        lists.push(apiFetch<{items: { sku_code: string; title: string }[]}>("/api/catalog/skus", { signal })
          .then(r => r.items.map(s => ({ label: s.sku_code + " · " + s.title, key: "catalog" as const, ref: s.sku_code }))));
      }
      if (profile.allowed_modules.includes("ai_workbench")) {
        lists.push(apiFetch<{agents: {name: string; agent_id: string; scenario_key: string}[]}>("/api/ai/registry", { signal })
          .then(r => r.agents.filter(a => profile.role !== "approver" || BOSS_AGENT_KEYS.has(a.scenario_key)).map(a => ({ label: a.agent_id + " · " + a.name, key: "ai_workbench" as const, tab: "agents", ref: a.scenario_key }))));
      }
      if (profile.allowed_modules.includes("sales") && q) {
        lists.push(apiFetch<{items: {order_no: string; platform_order_no: string}[]}>("/api/sales-ads/orders?limit=10&q=" + encodeURIComponent(q), { signal })
          .then(r => r.items.map(o => ({ label: o.order_no + " · " + o.platform_order_no, key: "sales" as const, ref: o.order_no }))));
      }
      const results = await Promise.allSettled(lists);
      if (signal.aborted) return;
      setError(results.some(r => r.status === "rejected") ? "部分搜索结果暂时无法加载" : "");
      setHits(results.flatMap(r => r.status === "fulfilled" ? r.value : []));
    };
    const timer = window.setTimeout(load, 150);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [profile, q]);

  const results = [...modules, ...hits.filter(h => h.label.toLowerCase().includes(q))];
  function choose(hit: Hit) {
    close();
    navigate(hit.key, hit.tab, hit.ref);
  }
  return <AccessibleModal title="全局搜索" subtitle="搜索当前岗位可访问的模块、SKU、销售订单和 Agent" onClose={close}>
    <input className="w-full rounded-lg border border-slate-300 p-3" aria-label="搜索内容" placeholder="搜索 SKU / 单据 / Agent"
      value={query} onChange={e => setQuery(e.target.value)} onKeyDown={e => {
        if (e.key === "Enter" && !e.nativeEvent.isComposing && results.length) choose(results[0]);
      }} />
    {error && <p role="alert">{error}</p>}
    <div className="mt-3 max-h-[48vh] overflow-y-auto">
      {results.map(h => <button className="flex w-full items-center justify-between gap-2 rounded-lg p-2.5 text-left hover:bg-indigo-50"
        key={h.key + (h.ref ?? "")} onClick={() => choose(h)}>{h.label}<ArrowRight size={14} /></button>)}
      {!results.length && <p className="p-4 text-slate-500">未找到匹配的授权内容</p>}
    </div>
  </AccessibleModal>;
}

export function AppShell({
  activeNav, onSelectNav, onNavigate, users, currentUserId, profile, onChangeUser,
  onOpenTodos, unreadTodoCount, qwenStatus, onOpenCopilot, onResetDemo, onLogout, children,
}: AppShellProps) {
  const [collapsed, setCollapsed] = useState(false);
  const topBar = useRef<HTMLElement>(null);
  const sidebar = useRef<HTMLElement>(null);
  const shortcuts = useRef<HTMLElement>(null);
  const [moreBelow, setMoreBelow] = useState(false);
  const [modulesOpen, setModulesOpen] = useState(false);
  const [demoOpen, setDemoOpen] = useState(false);
  const [searching, setSearching] = useState(false);
  const [visited, setVisited] = useState(new Set<NavKey>());
  const groups = sections.map(g => ({ ...g, items: g.items.filter(([k]) => profile?.allowed_modules.includes(k)) }));
  const items = groups.flatMap(g => g.items);
  const scope = profile?.allowed_store_ids;
  const scopeText = scope?.includes("*") ? "全店铺" : scope?.map(v => v.replace("store-amz-", "").toUpperCase()).join(" / ");
  const toggle = () => setCollapsed(v => !v);

  useEffect(() => {
    if (profile?.allowed_modules.includes(activeNav)) setVisited(prev => new Set(prev).add(activeNav));
    window.scrollTo(0, 0);
  }, [activeNav, profile]);

  useEffect(() => {
    const bar = topBar.current;
    if (!bar) return;
    const observer = new ResizeObserver(() => {
      bar.parentElement?.style.setProperty("--ae-bar-height", bar.offsetHeight + "px");
    });
    observer.observe(bar);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    const nav = sidebar.current;
    if (!nav) return;
    const update = () => setMoreBelow(nav.scrollHeight > nav.clientHeight + nav.scrollTop + 1);
    const observer = new ResizeObserver(update);
    observer.observe(nav);
    nav.addEventListener("scroll", update);
    return () => { observer.disconnect(); nav.removeEventListener("scroll", update); };
  }, [profile, collapsed]);

  useEffect(() => {
    const nav = shortcuts.current;
    const active = nav?.querySelector<HTMLButtonElement>("[aria-current]");
    if (!nav || !active) return;
    const center = () => { nav.scrollLeft = active.offsetLeft - (nav.clientWidth - active.offsetWidth) / 2; };
    const observer = new ResizeObserver(center);
    observer.observe(nav);
    center();
    return () => observer.disconnect();
  }, [activeNav, profile]);

  useEffect(() => {
    function shortcut(e: KeyboardEvent) {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k" && !document.querySelector('[role="dialog"]')) {
        e.preventDefault();
        setSearching(true);
      }
    }
    window.addEventListener("keydown", shortcut);
    return () => window.removeEventListener("keydown", shortcut);
  }, []);

  function navButton([key, label, icon]: [NavKey, string, ReactNode]) {
    return <button key={key} title={label} aria-label={label} aria-current={key === activeNav ? "page" : undefined}
      onClick={() => { setModulesOpen(false); onSelectNav(key); }}><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{icon}</svg><span>{label}</span></button>;
  }

  return <div className={collapsed ? "aether compact" : "aether"}>
    <aside className="ae-side">
      <div className="ae-brand">
        <svg width="34" height="34" viewBox="0 0 36 36" aria-hidden="true">
          <path fill="#949aff" d="M1 32 15 4q3-5 6 0l3.6 7.2L14.5 32z" />
          <path fill="#f1f3ff" d="M15 4q3-5 6 0l14 28h-9L14 8z" />
          <path fill="#65d6de" d="M15 23h8l-4.5 9H10.5z" />
        </svg>
        <span>Aether ERP<small>AI COMMERCE OS</small></span>
      </div>
      <nav aria-label="主模块导航" ref={sidebar}>
        {groups.filter(g => g.items.length).map(g => <div key={g.title}>
          <div className="ae-group">{g.title}</div>{g.items.map(navButton)}
        </div>)}
      </nav>
      {moreBelow && <div className="ae-scroll-hint" aria-hidden="true">{collapsed ? "↓" : "更多模块 ↓"}</div>}
    </aside>
    <div className="ae-main">
      <header className="ae-top" ref={topBar}>
        <div className="ae-left">
          <button className="ae-toggle" onClick={toggle} aria-label="切换侧栏" aria-expanded={!collapsed}><PanelLeft size={17}/></button>
          <strong>{items.find(([k]) => k === activeNav)?.[1]}</strong>
          <button className="ae-search" onClick={() => setSearching(true)} aria-label="全局搜索" title="全局搜索 (Ctrl+K)">
            <Search size={17}/><span>搜索 SKU / 单据 / Agent</span><kbd>Ctrl K</kbd>
          </button>
        </div>
        <div className="ae-right">
          {profile?.demo && <button className="ae-demo" aria-label="演示工具" onClick={() => setDemoOpen(true)} aria-haspopup="dialog" title="演示工具">
            <span>演示数据 · </span>演示工具
          </button>}
          {profile?.demo ? <label className="ae-user" title="切换演示岗位">
            <span>{profile?.display_name.split("·")[0].trim()} <b>{profile?.job_title}</b></span>
            <small>{scopeText} · 演示</small>
            <select value={currentUserId} aria-label="切换演示岗位" onChange={e => onChangeUser(e.target.value)}>
              {users.filter(u => u.status !== "disabled").map(u => <option key={u.id} value={u.id}>{u.display_name}</option>)}
            </select>
          </label> : <span>{profile?.display_name}</span>}
          <button className="ae-todos" onClick={onOpenTodos}>待办{unreadTodoCount > 0 && <b>{unreadTodoCount}</b>}</button>
          {profile?.demo && <button className="ae-exit" onClick={onLogout}>退出登录</button>}
          <button className="ae-copilot" aria-label="全局 Copilot" onClick={onOpenCopilot}><Sparkles size={17}/><span>全局 Copilot</span></button>
        </div>
      </header>
      <div className="ae-mobile">
        <button className="ae-modules" aria-haspopup="dialog" onClick={() => setModulesOpen(true)}>
          <PanelLeft size={16} aria-hidden/>全部模块
        </button>
        <nav className="ae-shortcuts" aria-label="移动端业务导航" ref={shortcuts}>{items.map(navButton)}</nav>
      </div>
      <main className="ae-content">
        <WorkspaceContext.Provider value={{user:profile,go:onNavigate}}>{children}</WorkspaceContext.Provider>
      </main>
    </div>
    {modulesOpen && <AccessibleModal title="全部模块" maxWidth="max-w-lg" onClose={() => setModulesOpen(false)}>
      <nav className="ae-module-menu" aria-label="所有授权模块">
        {groups.filter(g => g.items.length).map(g => <section key={g.title}>
          <h3>{g.title}</h3><div>{g.items.map(navButton)}</div>
        </section>)}
      </nav>
    </AccessibleModal>}
    {demoOpen && <AccessibleModal title="演示工具" maxWidth="max-w-lg" onClose={() => setDemoOpen(false)}>
      <div className="demo-tools">
        <p>演示数据 · V2.14 · {qwenStatus.llm_model} · 知识片段 {qwenStatus.rag_chunks} 条</p>
        <section><h3>模块浏览进度</h3>
          <p>本次已访问 {items.filter(([key]) => visited.has(key)).length} / {items.length} 个授权模块</p>
          <progress value={items.filter(([key]) => visited.has(key)).length} max={items.length || 1} aria-label="模块浏览进度"/>
        </section>
        {profile?.role === "admin" && qwenStatus.demo_reset_allowed && <section>
          <h3>恢复期初数据</h3><p>重置会清空当前演示库的业务单据和授权改动。</p>
          <button onClick={() => {
            if (window.confirm("将清空当前演示库的业务单据和授权改动，恢复期初数据。确认重置？")) {
              setDemoOpen(false);
              onResetDemo();
            }
          }}><RotateCcw size={15}/>重置演示数据</button>
        </section>}
      </div>
    </AccessibleModal>}
    {searching && profile && <GlobalSearch profile={profile} close={() => setSearching(false)} navigate={onNavigate}/>}
  </div>;
}
