import { type ReactNode } from "react";
import { AlertCircle } from "lucide-react";
import { Badge, AccessibleModal } from "@/components/ui/primitives";
import type { POStatus } from "@/lib/api";

export const inputClass = "h-9 w-full rounded-lg border border-slate-300 bg-white px-3 text-sm text-slate-800 outline-none transition focus:border-indigo-500 focus:ring-2 focus:ring-indigo-100 disabled:bg-slate-100 disabled:text-slate-500";
export const thClass = "whitespace-nowrap px-4 py-3 text-xs font-medium text-slate-500";
export const tdClass = "px-4 py-3 align-top text-xs text-slate-700";
export const statusLabels: Record<POStatus, string> = {
  draft: "草稿", submitted: "待审批", approved: "已审批待到货", rejected: "已驳回",
  partially_received: "部分收货", received: "已收完", closed: "短装结案", cancelled: "已取消",
};
export const recLabels: Record<string, string> = { open: "待处理", draft_created: "AI 草稿待审批", converted_to_po: "已转采购单", dismissed: "已忽略" };
export const draftLabels: Record<string, string> = { pending_approval: "待审批", executed: "已执行", rejected: "已驳回", expired: "已过期" };
export function money(amount: number, currency: string) {
  return `${currency} ${Number(amount).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}
export function errorText(error: unknown) { return error instanceof Error ? error.message : String(error); }
export function timestamp(value: string | null) {
  if (!value) return "—";
  // SQLite may omit the offset on UTC timestamps returned by the backend.
  const normalized = /([zZ]|[+-]\d{2}:\d{2})$/.test(value) ? value : `${value}Z`;
  return new Date(normalized).toLocaleString("zh-CN", { hour12: false });
}
export function ErrorBox({ children }: { children: ReactNode }) {
  return <div role="alert" className="flex gap-2 rounded-lg border border-rose-200 bg-rose-50 p-3 text-sm text-rose-800"><AlertCircle className="mt-0.5 h-4 w-4 shrink-0" /><div>{children}</div></div>;
}
export function Empty({ children = "当前筛选范围暂无记录" }: { children?: ReactNode }) {
  return <div className="px-6 py-12 text-center text-sm text-slate-400">{children}</div>;
}
export function POStatusBadge({ status }: { status: POStatus }) {
  return <Badge tone={status === "received" ? "emerald" : status === "submitted" ? "amber" : status === "rejected" ? "rose" : ["cancelled", "closed", "draft"].includes(status) ? "slate" : "indigo"}>{statusLabels[status]}</Badge>;
}
export function Progress({ received, ordered }: { received: number; ordered: number }) {
  return <div className="mt-1.5 h-1.5 w-full min-w-24 overflow-hidden rounded-full bg-slate-100"><div className="h-full rounded-full bg-emerald-500 transition-all" style={{ width: `${Math.min(100, ordered ? received / ordered * 100 : 0)}%` }} /></div>;
}
export function Modal({ title, children, onClose, drawer = false, footer }: { title: string; children: ReactNode; onClose: () => void; drawer?: boolean; footer?: ReactNode }) {
  return <AccessibleModal title={title} onClose={onClose} drawer={drawer} footer={footer}>{children}</AccessibleModal>;
}
