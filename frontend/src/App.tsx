import { Fragment, lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import {
  apiFetch,
  setCurrentDemoUser,
  type DeepLinkTarget,
  type DemoUser,
  type NavModuleKey,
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
  const [currentUserId, setCurrentUserId] = useState("u-admin");
  const [profile, setProfile] = useState<UserProfile | null>(null);
  const [identityError, setIdentityError] = useState("");
  const identityRequest = useRef(0);
  const [unreadTodos, setUnreadTodos] = useState(0);
  const [userVersion, setUserVersion] = useState(0);

  const [executiveView, setExecutiveView] = useState(false);
  const [authModalOpen, setAuthModalOpen] = useState(false);
  const [todoDrawerOpen, setTodoDrawerOpen] = useState(false);
  const [copilotOpen, setCopilotOpen] = useState(false);
  const [copilotPrompt, setCopilotPrompt] = useState<string | null>(null);
  const [deepLink, setDeepLink] = useState<DeepLinkTarget | null>(null);

  const [qwenStatus, setQwenStatus] = useState({
    qwen_enabled: false,
    llm_model: "deterministic-fallback",
    rag_chunks: 0,
  });

  const refreshIdentity = useCallback(async (navigateHome = false, nextProfile?: UserProfile) => {
    const request = ++identityRequest.current;
    setIdentityError("");
    try {
      const [me, uRes] = await Promise.all([
        nextProfile ?? apiFetch<UserProfile>("/api/system/me"),
        apiFetch<{ items: DemoUser[] }>("/api/system/users"),
      ]);
      if (request !== identityRequest.current) return;
      setProfile(me);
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
  }, []);

  useEffect(() => {
    void refreshIdentity(false);
    apiFetch<{ qwen_enabled: boolean; llm_model: string; rag_chunks: number }>("/api/health")
      .then(setQwenStatus)
      .catch(console.error);
  }, [refreshIdentity]);

  function applyIdentitySwitch(uid: string, nextProfile?: UserProfile) {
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

  function handleNavigateDeepLink(module: NavModuleKey, tab?: string | null, refId?: string | null) {
    if (profile && !profile.allowed_modules.includes(module)) {
      if (profile.allowed_modules.includes("ai_workbench")) {
        setActiveNav("ai_workbench");
      }
      return;
    }
    setActiveNav(module);
    setDeepLink({ module, tab, refId, nonce: Date.now() });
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
        onOpenAuthModal={() => setAuthModalOpen(true)}
        onOpenTodos={() => setTodoDrawerOpen(true)}
        unreadTodoCount={unreadTodos}
        executiveView={executiveView}
        onToggleExecutiveView={() => setExecutiveView((v) => !v)}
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
                userVersion={userVersion}
                profile={profile}
                executiveView={executiveView}
                onOpenTodos={() => setTodoDrawerOpen(true)}
                onAskCopilot={(prompt) => {
                  setCopilotPrompt(prompt);
                  setCopilotOpen(true);
                }}
                onNavigate={(m) => setActiveNav(m)}
              />
            )}
            {activeNav === "catalog" && (
              <CatalogPage userVersion={userVersion} profile={profile} deepLink={deepLink} />
            )}
            {activeNav === "procurement" && (
              <ProcurementPage
                userVersion={userVersion}
                highlightRef={deepLink?.module === "procurement" ? deepLink.refId : null}
              />
            )}
            {activeNav === "sales" && (
              <SalesAdsPage mode="sales" userVersion={userVersion} profile={profile} deepLink={deepLink} />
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
              <AIWorkbenchPage userVersion={userVersion} profile={profile} />
            )}
            {activeNav === "system" && (
              <SystemPage
                userVersion={userVersion}
                onPermissionsChanged={() => {
                  void refreshIdentity(false);
                }}
              />
            )}
          </Suspense>
        )}
      </AppShell>

      <AuthModal
        open={authModalOpen}
        onClose={() => setAuthModalOpen(false)}
        users={users}
        currentUserId={currentUserId}
        onLoggedIn={(nextProfile) => applyIdentitySwitch(nextProfile.user_id, nextProfile)}
      />

      <HandoffDrawer
        open={todoDrawerOpen}
        onClose={() => setTodoDrawerOpen(false)}
        onNavigate={handleNavigateDeepLink}
        onUnreadChanged={setUnreadTodos}
      />

      <CopilotDrawer
        open={copilotOpen}
        onClose={() => setCopilotOpen(false)}
        initialPrompt={copilotPrompt}
      />
    </Fragment>
  );
}

export default App;
