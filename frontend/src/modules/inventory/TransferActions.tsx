import { useState } from "react";
import { apiFetch } from "@/lib/api";
import { AccessibleModal, Button, erpInputClass } from "@/components/ui/primitives";
import { validPlanQuantity } from "./transferRoutes";

interface Plan {
  id: string; plan_no: string; actions: string[]; reject_reason?: string;
  items: {sku_id: string; sku_code: string; planned_qty: number}[];
}
const titles = { revise: "修改数量", submit: "提交审批", "approve-lock": "审批锁库",
  reject: "驳回", ship: "装柜发运", cancel: "取消计划" };
type Action = keyof typeof titles;

export function TransferActions({ plan, saved }: {plan: Plan; saved: (text:string) => void}) {
  const [active, setActive] = useState<Action | null>(null);
  const [reason, setReason] = useState("");
  const [counts, setCounts] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const valid = active === "reject" ? !!reason.trim() : active !== "revise" || counts.every(validPlanQuantity);
  async function save(action: Action) {
    if (busy) return;
    setBusy(true);
    setError("");
    const data = action === "reject" ? { reason: reason.trim() } : action === "revise" ? {
      items: plan.items.map((line,i) => ({ sku_id: line.sku_id, planned_qty: Number(counts[i]) })),
    } : {};
    try {
      await apiFetch("/api/inventory/fba-plans/" + plan.id + "/" + action,
        {method:"POST", body:JSON.stringify(data)});
      setActive(null);
      saved(plan.plan_no + " · " + titles[action] + "成功");
    } catch(e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  }
  return <>
    {plan.reject_reason && <p className="w-full text-xs text-amber-800">驳回原因　{plan.reject_reason}</p>}
    {(Object.keys(titles) as Action[]).filter(action => plan.actions?.includes(action)).map(action =>
      <Button key={action} disabled={busy} size="sm" variant={action === "ship" ? "primary" : "outline"}
        onClick={() => {
          setError("");
          if (action === "reject" || action === "revise" || action === "cancel") {
            setCounts(plan.items.map(i => String(i.planned_qty)));
            setReason("");
            setActive(action);
          } else void save(action);
        }}>{titles[action]}</Button>)}
    {active && <AccessibleModal title={titles[active] + " · " + plan.plan_no}
      maxWidth="max-w-md" onClose={() => { if (!busy) setActive(null); }}
      footer={<><Button disabled={busy} variant="outline" onClick={() => setActive(null)}>返回</Button>
        <Button disabled={!valid || busy} onClick={() => void save(active)}>确认{titles[active]}</Button></>}>
      {active === "reject" ? <label>驳回原因<input className={erpInputClass} value={reason} maxLength={255}
        onChange={e=>setReason(e.target.value)}/></label> : active === "revise" ?
        plan.items.map((item,i) => <label className="block mb-3" key={item.sku_id}>{item.sku_code} 计划数量
          <input className={erpInputClass} value={counts[i]} inputMode="numeric"
            onChange={e=>setCounts(counts.map((v,j)=>i===j?e.target.value:v))}/></label>) :
        <p>取消后将关闭相关待办并释放已锁定的库存。</p>}
      {error && <p role="alert" className="text-rose-700">{error}</p>}
    </AccessibleModal>}
    {!active && error && <p role="alert" className="text-rose-700 text-xs">{error}</p>}
  </>;
}
