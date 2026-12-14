import { useEffect, useState, type ReactNode } from "react";
import {
  ArrowRight, Box, FileText, LayoutGrid, ListEnd, PanelLeft, RotateCcw,
  Search, ShieldCheck, Sparkles, Target, Truck, Wallet, type LucideIcon,
} from "lucide-react";
import { BOSS_AGENT_KEYS, apiFetch, type DemoUser, type NavModuleKey, type UserProfile } from "@/lib/api";
import { AccessibleModal } from "@/components/ui/primitives";
import "./shell.css";

export type NavKey = NavModuleKey;
const sections: { title: string; items: [NavKey, string, LucideIcon][] }[] = [
  { title: "经营管理", items: [
    ["dashboard", "经营驾驶舱", LayoutGrid], ["catalog", "商品中心", Box],
    ["procurement", "采购供应链", ListEnd], ["sales", "销售中心", FileText], ["ads", "广告中心", Target],
  ] },
  { title: "履约与财务", items: [
    ["inventory", "库存仓储", Box], ["logistics", "物流履约", Truck],
    ["finance", "财务中心", Wallet], ["rma", "售后中心", RotateCcw],
  ] },
  { title: "智能协作", items: [["ai_workbench", "AI 工作台", Sparkles], ["system", "系统管理", ShieldCheck]] },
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
  qwenStatus: { qwen_enabled: boolean; llm_model: string; rag_chunks: number };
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
    function shortcut(e: KeyboardEvent) {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k" && !document.querySelector('[role="dialog"]')) {
        e.preventDefault();
        setSearching(true);
      }
    }
    window.addEventListener("keydown", shortcut);
    return () => window.removeEventListener("keydown", shortcut);
  }, []);

  function navButton([key, label, Icon]: [NavKey, string, LucideIcon]) {
    return <button key={key} title={label} aria-label={label} aria-current={key === activeNav ? "page" : undefined}
      onClick={() => onSelectNav(key)}><Icon size={18} strokeWidth={1.75} /><span>{label}</span></button>;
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
      <nav aria-label="主模块导航">
        {groups.filter(g => g.items.length).map(g => <div key={g.title}>
          <div className="ae-group">{g.title}</div>{g.items.map(navButton)}
        </div>)}
      </nav>
      <div className="ae-tools">
        <button onClick={toggle} title={collapsed ? "展开导航" : "折叠导航"}><PanelLeft size={17}/><span>{collapsed ? "展开导航" : "折叠导航"}</span></button>
        {profile?.role === "admin" && <button title="重置演示数据" onClick={() => {
          if (window.confirm("将清空当前演示库的业务单据和授权改动，恢复期初数据。确认重置？")) onResetDemo();
        }}><RotateCcw size={17}/><span>重置演示数据 · <b>{visited.size}/{items.length}</b></span></button>}
      </div>
    </aside>
    <div className="ae-main">
      <header className="ae-top">
        <div className="ae-left">
          <button className="ae-toggle" onClick={toggle} aria-label="切换侧栏" aria-expanded={!collapsed}><PanelLeft size={17}/></button>
          <strong>{items.find(([k]) => k === activeNav)?.[1]}</strong>
          <button className="ae-search" onClick={() => setSearching(true)} aria-label="全局搜索" title="全局搜索 (Ctrl+K)">
            <Search size={17}/><span>搜索 SKU / 单据 / Agent</span><kbd>Ctrl K</kbd>
          </button>
        </div>
        <div className="ae-right">
          <span className="ae-demo" title={qwenStatus.llm_model + " · RAG " + qwenStatus.rag_chunks + " 条"}>● 演示数据 · V2.14</span>
          <label className="ae-user" title="切换演示岗位">
            <span>{profile?.display_name.split("·")[0].trim()} <b>{profile?.job_title}</b></span>
            <small>{scopeText} · 演示</small>
            <select value={currentUserId} aria-label="切换演示岗位" onChange={e => onChangeUser(e.target.value)}>
              {users.filter(u => u.status !== "disabled").map(u => <option key={u.id} value={u.id}>{u.display_name}</option>)}
            </select>
          </label>
          <button className="ae-todos" onClick={onOpenTodos}>待办{unreadTodoCount > 0 && <b>{unreadTodoCount}</b>}</button>
          <button className="ae-exit" onClick={onLogout}>退出登录</button>
          <button className="ae-copilot" aria-label="全局 Copilot" onClick={onOpenCopilot}><Sparkles size={17}/><span>全局 Copilot</span></button>
        </div>
      </header>
      <nav className="ae-mobile" aria-label="移动端业务导航">{items.map(navButton)}</nav>
      <main className="ae-content">{children}</main>
    </div>
    {searching && profile && <GlobalSearch profile={profile} close={() => setSearching(false)} navigate={onNavigate}/>}
  </div>;
}
