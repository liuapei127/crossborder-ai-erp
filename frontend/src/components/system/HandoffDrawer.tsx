import { useEffect, useState } from "react";
import { ArrowRight, Bell, CheckCircle2, Inbox } from "lucide-react";
import { apiFetch, type HandoffTodoItem, type NavModuleKey } from "@/lib/api";
import { AccessibleModal, Badge, Button, CopyCode, PillSwitch } from "@/components/ui/primitives";

const ROLE_LABELS: Record<string, string> = {
  system: "系统监控",
  admin: "系统管理员",
  approver: "老板终审",
  pm: "产品经理 (PM)",
  operator: "店铺运营",
  ads_specialist: "广告投手",
  sales_cs: "销售客服",
  buyer: "采购专员",
  warehouse: "仓库主管",
  finance: "财务专员",
};

export const MODULE_LABELS: Record<NavModuleKey, string> = {
  dashboard: "经营驾驶舱",
  catalog: "商品中心",
  procurement: "采购供应链",
  sales: "销售中心",
  inventory: "库存仓储",
  logistics: "物流履约",
  ads: "广告中心",
  finance: "财务中心",
  rma: "售后中心",
  ai_workbench: "AI 工作台",
  system: "系统管理",
};

export function HandoffDrawer({
  open,
  onClose,
  onNavigate,
  onUnreadChanged,
}: {
  open: boolean;
  onClose: () => void;
  onNavigate: (module: NavModuleKey, tab?: string | null, refId?: string | null) => void;
  onUnreadChanged: (unread: number) => void;
}) {
  const [items, setItems] = useState<HandoffTodoItem[]>([]);
  const [coordTasks, setCoordTasks] = useState<
    {
      case_id: string;
      case_no: string;
      sku_code: string;
      case_title: string;
      task_id: string;
      seq: number;
      title: string;
      hint: string;
      target_module: NavModuleKey;
      target_tab?: string | null;
      status: string;
      receipt_note?: string | null;
    }[]
  >([]);
  const [filter, setFilter] = useState<"open" | "all">("open");
  const [loading, setLoading] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  async function loadCoordinationTasks() {
    const coordRes = await apiFetch<{ items: any[] }>("/api/system/coordination").catch(() => ({ items: [] }));
    const mine: typeof coordTasks = [];
    for (const c of coordRes.items || []) {
      if (c.status !== "open") continue;
      for (const t of c.tasks || []) {
        if (t.can_submit_receipt) {
          mine.push({
            case_id: c.id,
            case_no: c.case_no,
            sku_code: c.sku_code,
            case_title: c.title,
            task_id: t.id,
            seq: t.seq,
            title: t.title,
            hint: t.hint || "",
            target_module: t.target_module,
            target_tab: t.target_tab,
            status: t.status,
            receipt_note: t.receipt_note,
          });
        }
      }
    }
    setCoordTasks(mine);
  }

  async function loadAndMarkRead() {
    setLoading(true);
    setErr(null);
    try {
      const [res] = await Promise.all([
        apiFetch<{ items: HandoffTodoItem[]; unread_count: number }>("/api/system/todos"),
        loadCoordinationTasks(),
      ]);
      setItems(res.items);
      if (res.unread_count > 0) {
        const marked = await apiFetch<{ items: HandoffTodoItem[]; unread_count: number }>("/api/system/todos/mark-all-read", {
          method: "POST",
        });
        setItems(marked.items);
        onUnreadChanged(marked.unread_count);
      } else {
        onUnreadChanged(0);
      }
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }

  async function handleCoordReceipt(task: (typeof coordTasks)[number]) {
    const note = window.prompt(`登记 ${task.case_no}「${task.title}」执行回执`, task.receipt_note || "")?.trim();
    if (!note) return;
    if (Array.from(note).length < 2) { setErr("执行回执至少填写 2 个字符"); return; }
    setBusyId(task.task_id);
    setErr(null);
    try {
      await apiFetch(`/api/system/coordination/${task.case_id}/tasks/${task.task_id}/receipt`, {
        method: "POST",
        body: JSON.stringify({ note }),
      });
      await loadAndMarkRead();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusyId(null);
    }
  }

  useEffect(() => {
    if (open) {
      void loadAndMarkRead();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  if (!open) return null;

  async function handleResolve(id: string) {
    setBusyId(id);
    setErr(null);
    try {
      await apiFetch(`/api/system/todos/${id}/resolve`, { method: "POST" });
      const res = await apiFetch<{ items: HandoffTodoItem[]; unread_count: number }>("/api/system/todos");
      setItems(res.items);
      onUnreadChanged(res.unread_count);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusyId(null);
    }
  }

  const openCount = items.filter((i) => i.status === "open").length;
  const filtered = filter === "open" ? items.filter((i) => i.status === "open") : items;

  return (
    <AccessibleModal
      title="我的待办与跨岗位交接箱"
      subtitle="首次打开自动标记已读；未办结事项保留在交接箱，业务流转或手动结案后归档"
      onClose={onClose}
      drawer
      maxWidth="max-w-xl"
    >
      <div className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <PillSwitch
            ariaLabel="待办状态筛选"
            value={filter}
            onChange={setFilter}
            options={[
              { key: "open", label: "待处理事项", count: openCount },
              { key: "all", label: "全部记录", count: items.length },
            ]}
          />
          <Badge tone="amber">演示数据 · 跨岗流转</Badge>
        </div>

        {err && (
          <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800">{err}</div>
        )}

        {coordTasks.length > 0 && (
          <div className="space-y-2 rounded-xl border border-indigo-200 bg-indigo-50/40 p-3">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs font-semibold text-indigo-900">
              <span>PM 指派的跨部门协同子任务 ({coordTasks.filter((t) => t.status !== "done").length} 待回执)</span>
              <Badge tone="indigo">完成后由 PM 复核结案</Badge>
            </div>
            {coordTasks.map((t) => (
              <div key={t.task_id} className="rounded-lg border border-slate-200 bg-white p-3 text-xs">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold text-slate-900">
                    {t.case_no} · #{t.seq} {t.title}
                  </span>
                  <Badge tone={t.status === "done" ? "emerald" : "amber"}>
                    {t.status === "done" ? "已登记回执" : "待登记回执"}
                  </Badge>
                </div>
                <p className="mt-1 text-slate-600">{t.receipt_note || t.hint}</p>
                <div className="mt-2 flex flex-wrap items-center gap-2">
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={busyId === t.task_id}
                    onClick={() => void handleCoordReceipt(t)}
                  >
                    <CheckCircle2 className="h-3.5 w-3.5" />
                    {t.status === "done" ? "更新回执" : "登记回执"}
                  </Button>
                  <Button
                    size="sm"
                    onClick={() => {
                      onNavigate(t.target_module, t.target_tab, t.sku_code);
                      onClose();
                    }}
                  >
                    查看源单
                    <ArrowRight className="h-3.5 w-3.5" />
                  </Button>
                </div>
              </div>
            ))}
          </div>
        )}

        {loading ? (
          <div className="py-10 text-center text-xs text-[#64748B]">正在加载当前岗位授权待办…</div>
        ) : filtered.length === 0 ? (
          <div className="flex flex-col items-center justify-center rounded-xl border border-dashed border-slate-200 py-12 text-center">
            <Inbox className="h-7 w-7 text-slate-300" />
            <div className="mt-2 text-xs font-medium text-slate-600">当前无待处理交接事项</div>
            <div className="mt-0.5 text-[11px] text-[#64748B]">上游岗位提审、授权退货或产生对账差异时会自动推送至此</div>
          </div>
        ) : (
          <div className="space-y-2.5">
            {filtered.map((t) => {
              const isDone = t.status === "done";
              return (
                <div
                  key={t.id}
                  className={`rounded-xl border p-3.5 text-xs transition ${
                    isDone ? "border-slate-200 bg-slate-50/60 opacity-80" : "border-indigo-200/80 bg-white shadow-2xs"
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge tone={isDone ? "emerald" : "indigo"}>
                        {isDone ? "已办结" : "待处理"}
                      </Badge>
                      <span className="text-[11px] text-[#64748B]">
                        来自 <b className="text-slate-700">{ROLE_LABELS[t.source_role] || t.source_role}</b>
                        {" → "}
                        目标模块 <b className="text-indigo-700">{MODULE_LABELS[t.target_module] || t.target_module}</b>
                      </span>
                    </div>
                    <CopyCode text={t.ref_id} />
                  </div>

                  <div className="mt-2 font-semibold text-[#171826]">{t.title}</div>
                  {t.detail && <p className="mt-1 text-xs text-[#64748B]">{t.detail}</p>}

                  <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 pt-2.5">
                    <span className="inline-flex items-center gap-1 text-[11px] text-[#64748B]">
                      <Bell className="h-3 w-3" />
                      {t.store_id ? `站点 ${t.store_id}` : "全站"}
                      {t.warehouse_id ? ` · 仓 ${t.warehouse_id}` : ""}
                    </span>
                    <div className="flex items-center gap-2">
                      {!isDone && (
                        <Button
                          size="sm"
                          variant="outline"
                          disabled={busyId === t.id}
                          onClick={() => handleResolve(t.id)}
                        >
                          <CheckCircle2 className="h-3.5 w-3.5" />
                          标记结案
                        </Button>
                      )}
                      <Button
                        size="sm"
                        onClick={() => {
                          onNavigate(t.target_module, t.target_tab, t.ref_id);
                          onClose();
                        }}
                      >
                        一键直达处理
                        <ArrowRight className="h-3.5 w-3.5" />
                      </Button>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </AccessibleModal>
  );
}
