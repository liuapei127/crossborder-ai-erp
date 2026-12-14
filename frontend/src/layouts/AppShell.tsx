import type { ReactNode } from "react";
import {
  BarChart3,
  Bell,
  Bot,
  Boxes,
  DollarSign,
  Eye,
  KeyRound,
  LayoutDashboard,
  Megaphone,
  Package,
  RefreshCcw,
  RotateCcw,
  ShieldCheck,
  ShoppingCart,
  Sparkles,
  Truck,
  UserCheck,
} from "lucide-react";
import type { DemoUser, NavModuleKey, UserProfile } from "@/lib/api";
import { Badge, Button } from "@/components/ui/primitives";

export type NavKey = NavModuleKey;

export const NAV_ITEMS: { key: NavKey; label: string; shortLabel: string; icon: typeof LayoutDashboard }[] = [
  { key: "dashboard", label: "经营驾驶舱 & 晨报", shortLabel: "驾驶舱", icon: LayoutDashboard },
  { key: "catalog", label: "商品中心 & Listing", shortLabel: "商品", icon: Package },
  { key: "procurement", label: "采购供应链 & 补货", shortLabel: "采购", icon: ShoppingCart },
  { key: "sales", label: "销售中心", shortLabel: "销售", icon: BarChart3 },
  { key: "inventory", label: "库存仓储", shortLabel: "仓储", icon: Boxes },
  { key: "logistics", label: "物流履约", shortLabel: "物流", icon: Truck },
  { key: "ads", label: "广告中心", shortLabel: "广告", icon: Megaphone },
  { key: "finance", label: "财务中心", shortLabel: "财务", icon: DollarSign },
  { key: "rma", label: "售后中心", shortLabel: "售后", icon: RotateCcw },
  { key: "ai_workbench", label: "AI 工作台", shortLabel: "AI", icon: Sparkles },
  { key: "system", label: "系统管理与审计", shortLabel: "系统", icon: ShieldCheck },
];

function shortRoleLabel(u: DemoUser): string {
  const parts = u.display_name.split("·").map((s) => s.trim());
  return parts.length > 1 ? `${parts[0]} · ${parts[1].replace(/\(.*\)/, "")}` : u.display_name;
}

interface AppShellProps {
  activeNav: NavKey;
  onSelectNav: (key: NavKey) => void;
  users: DemoUser[];
  currentUserId: string;
  profile: UserProfile | null;
  onChangeUser: (userId: string) => void;
  onOpenAuthModal: () => void;
  onOpenTodos: () => void;
  unreadTodoCount: number;
  executiveView: boolean;
  onToggleExecutiveView: () => void;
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
  profile,
  onChangeUser,
  onOpenAuthModal,
  onOpenTodos,
  unreadTodoCount,
  executiveView,
  onToggleExecutiveView,
  qwenStatus,
  onOpenCopilot,
  onResetDemo,
  children,
}: AppShellProps) {
  const visibleNavItems = profile
    ? NAV_ITEMS.filter((item) => profile.allowed_modules.includes(item.key))
    : [];

  const activeUsers = users.filter((u) => u.status !== "disabled" || u.id === currentUserId);

  return (
    <div className="flex min-h-screen flex-col bg-[#F6F7FB] text-[#4A4D63]">
      <header className="sticky top-0 z-30 flex flex-wrap items-center justify-between gap-2.5 border-b border-[#E7E9F1] bg-white/95 px-4 py-2.5 backdrop-blur sm:px-5">
        <div className="flex items-center gap-3">
          <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-indigo-600 text-xs font-bold tracking-tight text-white shadow-xs">
            AE
          </div>
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-sm font-bold text-[#171826]">Aether 跨境电商 AI ERP</span>
              <Badge tone="amber">演示数据 · V2.14</Badge>
              <Badge tone={qwenStatus.qwen_enabled ? "emerald" : "slate"} className="hidden sm:inline-flex">
                {qwenStatus.qwen_enabled ? `Qwen: ${qwenStatus.llm_model}` : "确定性规则+模板降级"}
              </Badge>
              <Badge tone="sky" className="hidden md:inline-flex">
                RAG 知识切片: {qwenStatus.rag_chunks}
              </Badge>
            </div>
            <div className="hidden text-[11px] text-[#64748B] sm:block">
              Amazon 自营多站点 · 8 岗位动态 RBAC · 统一库存幂等事务 · 12 Agent 人机协同
            </div>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {profile?.role === "admin" && activeNav === "dashboard" && (
            <button
              type="button"
              aria-pressed={executiveView}
              onClick={onToggleExecutiveView}
              className={`inline-flex h-8 items-center gap-1.5 rounded-lg border px-2.5 text-xs font-medium transition cursor-pointer ${
                executiveView
                  ? "border-indigo-300 bg-indigo-50 text-indigo-700"
                  : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
              }`}
            >
              <Eye className="h-3.5 w-3.5" />
              管理层视角
            </button>
          )}

          <button
            type="button"
            onClick={onOpenTodos}
            className="relative inline-flex h-8 items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-2.5 text-xs font-medium text-slate-700 transition hover:border-indigo-300 hover:bg-indigo-50/40 cursor-pointer"
          >
            <Bell className="h-3.5 w-3.5 text-indigo-600" />
            <span>待办</span>
            {unreadTodoCount > 0 && (
              <span className="inline-flex h-4 min-w-4 items-center justify-center rounded-full bg-rose-600 px-1 text-[10px] font-bold text-white tabular-nums">
                {unreadTodoCount}
              </span>
            )}
          </button>

          <div className="flex items-center gap-1.5 rounded-lg border border-slate-200 bg-slate-50 px-2 py-1">
            <UserCheck className="h-3.5 w-3.5 shrink-0 text-indigo-600" />
            <select
              aria-label="切换演示岗位"
              value={currentUserId}
              onChange={(e) => onChangeUser(e.target.value)}
              className="max-w-[168px] sm:max-w-[210px] bg-transparent text-xs font-semibold text-[#171826] focus:outline-none cursor-pointer"
            >
              {activeUsers.map((u) => (
                <option key={u.id} value={u.id}>
                  {shortRoleLabel(u)}
                </option>
              ))}
            </select>
            <button
              type="button"
              title="打开账号密码登录与全岗位授权详情"
              onClick={onOpenAuthModal}
              className="rounded p-1 text-slate-500 hover:bg-white hover:text-indigo-600 cursor-pointer"
              aria-label="账号密码登录"
            >
              <KeyRound className="h-3.5 w-3.5" />
            </button>
          </div>

          {profile?.role === "admin" && (
            <Button size="sm" variant="outline" onClick={onResetDemo} title="重置演示数据库至期初状态">
              <RefreshCcw className="h-3.5 w-3.5" />
              <span className="hidden lg:inline">重置演示数据</span>
            </Button>
          )}

          <Button size="sm" variant="primary" onClick={onOpenCopilot}>
            <Bot className="h-3.5 w-3.5" />
            <span>全局 Copilot</span>
          </Button>
        </div>
      </header>

      {/* Mobile / Narrow-screen horizontal module bar */}
      <nav
        aria-label="移动端业务导航"
        className="flex gap-1 overflow-x-auto border-b border-[#E7E9F1] bg-white px-3 py-2 lg:hidden"
      >
        {visibleNavItems.map((item) => {
          const Icon = item.icon;
          const active = activeNav === item.key;
          return (
            <button
              key={item.key}
              type="button"
              onClick={() => onSelectNav(item.key)}
              className={`inline-flex shrink-0 items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-medium transition cursor-pointer ${
                active ? "bg-indigo-50 text-indigo-700" : "text-slate-600 hover:bg-slate-100"
              }`}
            >
              <Icon className="h-3.5 w-3.5" />
              <span>{item.shortLabel}</span>
            </button>
          );
        })}
      </nav>

      <div className="flex min-w-0 flex-1">
        <aside className="hidden w-60 shrink-0 flex-col justify-between border-r border-[#E7E9F1] bg-white p-3 lg:flex">
          <div>
            <div className="mb-2 px-2.5 text-[11px] font-semibold tracking-wider text-[#64748B]">
              业务域导航（按岗位授权）
            </div>
            <nav aria-label="主模块导航" className="space-y-0.5">
              {visibleNavItems.map((item) => {
                const Icon = item.icon;
                const active = activeNav === item.key;
                return (
                  <button
                    key={item.key}
                    type="button"
                    aria-current={active ? "page" : undefined}
                    onClick={() => onSelectNav(item.key)}
                    className={`flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-xs font-medium transition cursor-pointer ${
                      active
                        ? "border-l-[3px] border-l-indigo-600 bg-indigo-50/80 pl-[9px] font-semibold text-indigo-700"
                        : "text-[#4A4D63] hover:bg-slate-50 hover:text-[#171826]"
                    }`}
                  >
                    <span className="flex items-center gap-2.5">
                      <Icon className="h-4 w-4 shrink-0" />
                      {item.label}
                    </span>
                  </button>
                );
              })}
            </nav>
          </div>

          {profile && (
            <div className="mt-4 rounded-xl border border-slate-200/90 bg-slate-50/80 p-3 text-xs">
              <div className="flex items-center justify-between gap-1">
                <span className="font-bold text-[#171826]">{profile.job_title}</span>
                <Badge tone="indigo">{profile.username}</Badge>
              </div>
              <div className="mt-2 space-y-1 text-[11px] text-[#64748B]">
                <div>
                  店铺范围:{" "}
                  <span className="font-mono text-slate-700">
                    {profile.allowed_store_ids.join(", ") || "—"}
                  </span>
                </div>
                <div>
                  仓库范围:{" "}
                  <span className="font-mono text-slate-700">
                    {profile.allowed_warehouse_ids.join(", ") || "—"}
                  </span>
                </div>
              </div>
              {profile.sop_hint && (
                <p className="mt-2 border-t border-slate-200/80 pt-2 text-[11px] leading-relaxed text-[#64748B]">
                  SOP：{profile.sop_hint}
                </p>
              )}
            </div>
          )}
        </aside>

        <main className="min-w-0 flex-1 p-4 sm:p-6">{children}</main>
      </div>
    </div>
  );
}
