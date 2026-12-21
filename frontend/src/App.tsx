import { Fragment, lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import {
  apiFetch,
  setCurrentDemoUser,
  type DeepLinkTarget,
  type DemoUser,
  type NavModuleKey,
  type RecordScope,
  type UserProfile,
} from "@/lib/api";
import { AppShell, type NavKey } from "@/layouts/AppShell";
import { CopilotDrawer } from "@/components/ai/CopilotDrawer";
import { AuthModal } from "@/components/system/AuthModal";
import { HandoffDrawer } from "@/components/system/HandoffDrawer";
import { DashboardPage } from "@/modules/core/DashboardPage";

const ProcurementPage = lazy(() => import("@/modules/core/ProcurementPage").then(m => ({ default: m.ProcurementPage })));
const AIWorkbenchPage = lazy(() => import("@/modules/core/AIWorkbenchPage").then(m => ({ default: m.AIWorkbenchPage })));
const SystemPage = lazy(() => import("@/modules/core/SystemPage").then(m => ({ default: m.SystemPage })));
const CatalogPage = lazy(() => import("@/modules/catalog/CatalogPage").then(m => ({ default: m.CatalogPage })));
const SalesAdsPage = lazy(() => import("@/modules/sales_ads/SalesAdsPage").then(m => ({ default: m.SalesAdsPage })));
const InventoryLogisticsPage = lazy(() => import("@/modules/inventory/InventoryLogisticsPage").then(m => ({ default: m.InventoryLogisticsPage })));
const FinanceRmaPage = lazy(() => import("@/modules/finance_rma/FinanceRmaPage").then(m => ({ default: m.FinanceRmaPage })));

export function App() {
  const [activeNav, setActiveNav] = useState<NavKey>("dashboard");
  const [users, setUsers] = useState<DemoUser[]>([]);
  const [currentUserId, setCurrentUserId] = useState("");
  const [demo, setDemo] = useState(false);
  const [profile, setProfile] = useState<UserProfile | null>(null);
  const [identityError, setIdentityError] = useState("");
  const identityRequest = useRef(0);
  const [unreadTodos, setUnreadTodos] = useState(0);
  const [userVersion, setUserVersion] = useState(0);

  const [executiveView, setExecutiveView] = useState(false);
  const [loggedOut, setLoggedOut] = useState(() => sessionStorage.getItem("ae-logout") === "true");
  const [todoDrawerOpen, setTodoDrawerOpen] = useState(false);
  const [copilotOpen, setCopilotOpen] = useState(false);
  const [copilotPrompt, setCopilotPrompt] = useState<string | null>(null);
  const [deepLink, setDeepLink] = useState<DeepLinkTarget | null>(null);

  const [qwenStatus, setQwenStatus] = useState({
    demo_reset_allowed: false,
    qwen_enabled: false,
    llm_model: "deterministic-fallback",
    rag_chunks: 0,
    copilot_session_memory: false,
  });

  const refreshIdentity = useCallback(async (navigateHome = false, nextProfile?: UserProfile) => {
    const request = ++identityRequest.current;
    setIdentityError("");
    try {
      const [me, uRes] = await Promise.all([
        nextProfile ?? apiFetch<UserProfile>("/api/system/me"),
        demo ? apiFetch<{ items: DemoUser[] }>("/api/system/users") : Promise.resolve({items: []}),
      ]);
      if (request !== identityRequest.current) return;
      setProfile(me);
      setCurrentUserId(me.user_id);
      setUnreadTodos(me.unread_todo_count);
      setUsers(uRes.items);
      setActiveNav((prev) => {
        if (navigateHome || !me.allowed_modules.includes(prev)) {
          return me.home_module;
        }
        return prev;
      });
    } catch (e) {
      if (request === identityRequest.current) {
        setProfile(null);
        setIdentityError(e instanceof Error ? e.message : String(e));
      }
    }
  }, [demo]);

  useEffect(() => {
    let disposed = false;
    apiFetch<typeof qwenStatus & {demo: boolean}>("/api/health")
      .then(status => {
        if (disposed) return;
        setQwenStatus(status);
        setCurrentDemoUser(status.demo ? 'u-admin' : '');
        if (status.demo !== demo) setDemo(status.demo);
        else void refreshIdentity(false);
      }).catch(() => setIdentityError('无法确认运行模式，请刷新'));
    return () => { disposed = true; };
  }, [refreshIdentity, demo]);

  function applyIdentitySwitch(uid: string, nextProfile?: UserProfile) {
    sessionStorage.removeItem("ae-logout");
    setLoggedOut(false);
    setCurrentDemoUser(uid);
    setCurrentUserId(uid);
    setProfile(null);
    setUnreadTodos(0);
    setDeepLink(null);
    setCopilotOpen(false);
    setTodoDrawerOpen(false);
    setExecutiveView(false);
    setUserVersion((v) => v + 1);
    void refreshIdentity(true, nextProfile);
  }

  function handleNavigateDeepLink(module: NavModuleKey, tab?: string | null, refId?: string | null, scope?: RecordScope) {
    if (profile && !profile.allowed_modules.includes(module)) {
      if (profile.allowed_modules.includes("ai_workbench")) {
        setActiveNav("ai_workbench");
      }
      return;
    }
    if (module === "dashboard" && refId?.startsWith("PO-") && profile?.allowed_modules.includes("ai_workbench")) {
      module = "ai_workbench";
      tab = "approvals";
    }
    setActiveNav(module);
    setDeepLink({ module, tab, refId, scope, nonce: Date.now() });
  }

  async function handleResetDemo() {
    try {
      await apiFetch("/api/system/reset-demo-data", { method: "POST" });
      setDeepLink(null);
      setUserVersion((v) => v + 1);
      await refreshIdentity(false);
    } catch (e) {
      alert(e instanceof Error ? e.message : String(e));
    }
  }

  if (demo && loggedOut) return (
    <div className="grid min-h-screen place-items-center bg-[#252f4b] text-slate-800">
      <AuthModal open users={users} currentUserId="" onClose={() => {}} loginRequired
        onLoggedIn={me => applyIdentitySwitch(me.user_id, me)} />
    </div>
  );

  return (
    <Fragment key={userVersion}>
      <AppShell
        activeNav={activeNav}
        onSelectNav={(k) => {
          setDeepLink(null);
          setActiveNav(k);
        }}
        users={users}
        currentUserId={currentUserId}
        profile={profile}
        onChangeUser={(uid) => applyIdentitySwitch(uid)}
        onNavigate={handleNavigateDeepLink}
        onLogout={() => {
          sessionStorage.setItem("ae-logout", "true");
          setLoggedOut(true);
          setProfile(null);
          setCurrentDemoUser("");
        }}
        onOpenTodos={() => setTodoDrawerOpen(true)}
        unreadTodoCount={unreadTodos}
        qwenStatus={qwenStatus}
        onOpenCopilot={() => {
          setCopilotPrompt(null);
          setCopilotOpen(true);
        }}
        onResetDemo={handleResetDemo}
      >
        {!profile ? (
          identityError ? (
            <div role="alert" className="p-4 text-sm text-rose-800">
              岗位加载失败，{identityError}
              <button className="ml-3 underline" onClick={() => void refreshIdentity(true)}>重试</button>
            </div>
          ) : <p role="status">正在核对岗位权限…</p>
        ) : !profile.allowed_modules.includes(activeNav) ? (
          <div className="rounded-xl border border-rose-200 bg-rose-50 p-6 text-sm text-rose-800">
            403 权限拦截：当前岗位（{profile?.display_name}）无权访问模块 `{activeNav}`。
          </div>
        ) : (
          <Suspense fallback={<p role="status" className="p-4 text-sm">正在加载业务模块…</p>}>
            {activeNav === "dashboard" && (
              <DashboardPage
                deepLink={deepLink}
                userVersion={userVersion}
                profile={profile}
                executiveView={executiveView}
                onToggleExecutiveView={() => setExecutiveView(v => !v)}
                onOpenTodos={() => setTodoDrawerOpen(true)}
                onAskCopilot={(prompt) => {
                  setCopilotPrompt(prompt);
                  setCopilotOpen(true);
                }}
                onNavigate={handleNavigateDeepLink}
              />
            )}
            {activeNav === "catalog" && (
              <CatalogPage userVersion={userVersion} profile={profile} deepLink={deepLink} />
            )}
            {activeNav === "procurement" && (
              <ProcurementPage
                key={deepLink?.nonce}
                initialTab={deepLink?.module === "procurement" ? deepLink.tab : null}
                userVersion={userVersion}
                highlightRef={deepLink?.module === "procurement" ? deepLink.refId : null}
              />
            )}
            {activeNav === "sales" && (
              <SalesAdsPage key={deepLink?.nonce} mode="sales" userVersion={userVersion} profile={profile} deepLink={deepLink} />
            )}
            {activeNav === "ads" && (
              <SalesAdsPage mode="ads" userVersion={userVersion} profile={profile} deepLink={deepLink} />
            )}
            {activeNav === "inventory" && (
              <InventoryLogisticsPage mode="inventory" userVersion={userVersion} profile={profile} deepLink={deepLink} />
            )}
            {activeNav === "logistics" && (
              <InventoryLogisticsPage mode="logistics" userVersion={userVersion} profile={profile} deepLink={deepLink} />
            )}
            {activeNav === "finance" && (
              <FinanceRmaPage mode="finance" userVersion={userVersion} profile={profile} deepLink={deepLink} />
            )}
            {activeNav === "rma" && (
              <FinanceRmaPage mode="rma" userVersion={userVersion} profile={profile} deepLink={deepLink} />
            )}
            {activeNav === "ai_workbench" && (
              <AIWorkbenchPage userVersion={userVersion} profile={profile} deepLink={deepLink} go={handleNavigateDeepLink} ask={p=>{setCopilotPrompt(p);setCopilotOpen(true)}} />
            )}
            {activeNav === "system" && (
              <SystemPage
                userVersion={userVersion}
                deepLink={deepLink}
                onPermissionsChanged={() => {
                  void refreshIdentity(false);
                }}
              />
            )}
          </Suspense>
        )}
      </AppShell>

      <HandoffDrawer
        open={todoDrawerOpen}
        onClose={() => setTodoDrawerOpen(false)}
        onNavigate={handleNavigateDeepLink}
        onUnreadChanged={setUnreadTodos}
      />

      <CopilotDrawer
        profile={profile}
        onNavigate={handleNavigateDeepLink}
        open={copilotOpen && !!profile}
        hasServerMemory={qwenStatus.copilot_session_memory}
        onClose={() => setCopilotOpen(false)}
        initialPrompt={copilotPrompt}
      />
    </Fragment>
  );
}

export default App;
