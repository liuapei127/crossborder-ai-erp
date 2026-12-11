import { useEffect, useState } from "react";
import { apiFetch, setCurrentDemoUser, type DemoUser } from "@/lib/api";
import { AppShell, type NavKey } from "@/layouts/AppShell";
import { CopilotDrawer } from "@/components/ai/CopilotDrawer";
import { DashboardPage } from "@/modules/leader/DashboardPage";
import { ProcurementPage } from "@/modules/leader/ProcurementPage";
import { AIWorkbenchPage } from "@/modules/leader/AIWorkbenchPage";
import { CatalogPage } from "@/modules/member_a/CatalogPage";
import { SalesAdsPage } from "@/modules/member_b/SalesAdsPage";
import { InventoryLogisticsPage } from "@/modules/member_c/InventoryLogisticsPage";
import { FinanceRmaPage } from "@/modules/member_d/FinanceRmaPage";

export function App() {
  const [activeNav, setActiveNav] = useState<NavKey>("dashboard");
  const [users, setUsers] = useState<DemoUser[]>([]);
  const [currentUserId, setCurrentUserId] = useState("u-leader");
  const [userVersion, setUserVersion] = useState(0);
  const [copilotOpen, setCopilotOpen] = useState(false);
  const [qwenStatus, setQwenStatus] = useState({
    qwen_enabled: false,
    llm_model: "deterministic-fallback",
    rag_chunks: 0,
  });

  useEffect(() => {
    apiFetch<{ items: DemoUser[] }>("/api/system/users")
      .then((d) => setUsers(d.items))
      .catch(console.error);
    apiFetch<{ qwen_enabled: boolean; llm_model: string; rag_chunks: number }>("/api/health")
      .then(setQwenStatus)
      .catch(console.error);
  }, []);

  function handleChangeUser(uid: string) {
    setCurrentDemoUser(uid);
    setCurrentUserId(uid);
    setUserVersion((v) => v + 1);
  }

  async function handleResetDemo() {
    try {
      await apiFetch("/api/system/reset-demo-data", { method: "POST" });
      setUserVersion((v) => v + 1);
      alert("演示数据库已重置为初始状态。");
    } catch (e) {
      alert(e instanceof Error ? e.message : String(e));
    }
  }

  return (
    <>
      <AppShell
        activeNav={activeNav}
        onSelectNav={setActiveNav}
        users={users}
        currentUserId={currentUserId}
        onChangeUser={handleChangeUser}
        qwenStatus={qwenStatus}
        onOpenCopilot={() => setCopilotOpen(true)}
        onResetDemo={handleResetDemo}
      >
        {activeNav === "dashboard" && <DashboardPage userVersion={userVersion} />}
        {activeNav === "catalog" && <CatalogPage userVersion={userVersion} />}
        {activeNav === "procurement" && <ProcurementPage userVersion={userVersion} />}
        {activeNav === "sales" && <SalesAdsPage mode="sales" userVersion={userVersion} />}
        {activeNav === "ads" && <SalesAdsPage mode="ads" userVersion={userVersion} />}
        {activeNav === "inventory" && <InventoryLogisticsPage mode="inventory" userVersion={userVersion} />}
        {activeNav === "logistics" && <InventoryLogisticsPage mode="logistics" userVersion={userVersion} />}
        {activeNav === "finance" && <FinanceRmaPage mode="finance" userVersion={userVersion} />}
        {activeNav === "rma" && <FinanceRmaPage mode="rma" userVersion={userVersion} />}
        {activeNav === "ai_workbench" && <AIWorkbenchPage userVersion={userVersion} />}
      </AppShell>

      <CopilotDrawer open={copilotOpen} onClose={() => setCopilotOpen(false)} />
    </>
  );
}

export default App;
