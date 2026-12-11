import type { ReactNode } from "react";
import {
  BarChart3,
  Bot,
  Boxes,
  DollarSign,
  LayoutDashboard,
  Megaphone,
  Package,
  RefreshCcw,
  RotateCcw,
  ShoppingCart,
  Sparkles,
  Truck,
  UserCheck,
} from "lucide-react";
import type { DemoUser } from "@/lib/api";
import { Badge, Button } from "@/components/ui/primitives";

export type NavKey =
  | "dashboard"
  | "catalog"
  | "procurement"
  | "sales"
  | "inventory"
  | "logistics"
  | "ads"
  | "finance"
  | "rma"
  | "ai_workbench";

export const NAV_ITEMS: { key: NavKey; label: string; owner: string; icon: typeof LayoutDashboard }[] = [
  { key: "dashboard", label: "经营驾驶舱 & 晨报", owner: "组长", icon: LayoutDashboard },
  { key: "catalog", label: "商品中心 & Listing", owner: "A", icon: Package },
  { key: "procurement", label: "采购供应链 & 补货", owner: "组长", icon: ShoppingCart },
  { key: "sales", label: "销售中心", owner: "B", icon: BarChart3 },
  { key: "inventory", label: "库存仓储", owner: "C", icon: Boxes },
  { key: "logistics", label: "物流履约", owner: "C", icon: Truck },
  { key: "ads", label: "广告中心", owner: "B", icon: Megaphone },
  { key: "finance", label: "财务中心", owner: "D", icon: DollarSign },
  { key: "rma", label: "售后中心", owner: "D", icon: RotateCcw },
  { key: "ai_workbench", label: "AI 工作台", owner: "组长", icon: Sparkles },
];

interface AppShellProps {
  activeNav: NavKey;
  onSelectNav: (key: NavKey) => void;
  users: DemoUser[];
  currentUserId: string;
  onChangeUser: (userId: string) => void;
  qwenStatus: { qwen_enabled: boolean; llm_model: string; rag_chunks: number };
  onOpenCopilot: () => void;
  onResetDemo: () => void;
  children: ReactNode;
}

export function AppShell({
  activeNav,
  onSelectNav,
  users,
  currentUserId,
  onChangeUser,
  qwenStatus,
  onOpenCopilot,
  onResetDemo,
  children,
}: AppShellProps) {
  return (
    <div className="flex min-h-screen flex-col bg-slate-50">
      {/* Top Bar */}
      <header className="sticky top-0 z-30 flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 bg-white/95 px-5 py-3 backdrop-blur">
        <div className="flex items-center gap-3">
          <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-indigo-600 text-white font-bold">
            AI
          </div>
          <div>
            <div className="flex items-center gap-2">
              <span className="text-sm font-bold text-slate-900">跨境电商 AI ERP</span>
              <Badge tone="amber">演示数据 · DEMO</Badge>
              <Badge tone={qwenStatus.qwen_enabled ? "emerald" : "slate"}>
                {qwenStatus.qwen_enabled ? `Qwen: ${qwenStatus.llm_model}` : "确定性降级模式 (未配 Qwen Key)"}
              </Badge>
              <Badge tone="sky">RAG 切片: {qwenStatus.rag_chunks}</Badge>
            </div>
            <div className="text-[11px] text-slate-500">
              V1.3 脚手架 · FastAPI + LangChain + LangGraph + Hybrid RAG + React/shadcn
            </div>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="flex items-center gap-1.5 rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5">
            <UserCheck className="h-4 w-4 text-indigo-600" />
            <span className="text-xs text-slate-500">切换演示角色：</span>
            <select
              value={currentUserId}
              onChange={(e) => onChangeUser(e.target.value)}
              className="bg-transparent text-xs font-semibold text-slate-800 focus:outline-none cursor-pointer"
            >
              {users.map((u) => (
                <option key={u.id} value={u.id}>
                  {u.display_name} ({u.role})
                </option>
              ))}
            </select>
          </div>

          <Button size="sm" variant="outline" onClick={onResetDemo} title="仅 admin 角色可重置">
            <RefreshCcw className="h-3.5 w-3.5" />
            重置演示数据
          </Button>
          <Button size="sm" variant="primary" onClick={onOpenCopilot}>
            <Bot className="h-4 w-4" />
            全局 Copilot
          </Button>
        </div>
      </header>

      <div className="flex flex-1">
        {/* Left Navigation (10 Single-Owner Modules) */}
        <aside className="w-60 shrink-0 border-r border-slate-200 bg-white p-3">
          <div className="mb-2 px-2 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
            业务与 AI 垂直导航 (V1.3)
          </div>
          <nav className="space-y-1">
            {NAV_ITEMS.map((item) => {
              const Icon = item.icon;
              const active = activeNav === item.key;
              return (
                <button
                  key={item.key}
                  onClick={() => onSelectNav(item.key)}
                  className={`flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-xs font-medium transition cursor-pointer ${
                    active
                      ? "bg-indigo-50 text-indigo-700"
                      : "text-slate-600 hover:bg-slate-100 hover:text-slate-900"
                  }`}
                >
                  <span className="flex items-center gap-2.5">
                    <Icon className="h-4 w-4 shrink-0" />
                    {item.label}
                  </span>
                  <span
                    className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                      item.owner === "组长"
                        ? "bg-indigo-100 text-indigo-700"
                        : "bg-slate-100 text-slate-600"
                    }`}
                  >
                    {item.owner}
                  </span>
                </button>
              );
            })}
          </nav>
        </aside>

        {/* Main Workspace */}
        <main className="min-w-0 flex-1 p-6">{children}</main>
      </div>
    </div>
  );
}
