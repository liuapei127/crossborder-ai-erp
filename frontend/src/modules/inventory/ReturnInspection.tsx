import { ReturnScanFields, useReturnScan } from "./ReturnLabels";
import { useState } from "react";
import { apiFetch } from "@/lib/api";
import { AccessibleModal, Button, erpInputClass } from "@/components/ui/primitives";

interface ReturnLine {
  id: string; return_no: string; sku_code: string; requested_qty: number; received_qty: number;
}

export function ReturnInspection({ row, close, saved }: {
  row: ReturnLine; close: () => void; saved: (message: string) => void;
}) {
  const [counts, setCounts] = useState(["", "", ""]);
  const [note, setNote] = useState("");
  const [key] = useState(() => "qc-" + crypto.randomUUID());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const limit = row.requested_qty - row.received_qty;
  const [sellable_qty, damaged_qty, hold_qty] = counts.map(Number);
  const total = sellable_qty + damaged_qty + hold_qty;
  const scan = useReturnScan([sellable_qty, damaged_qty, hold_qty]);
  const valid = counts.every(s => /^\d*$/.test(s)) && total > 0 && total <= limit;
  async function save() {
    if (!valid || !scan.valid || busy) return;
    setBusy(true);
    setError("");
    try {
      const result = await apiFetch<{ return_order: { remaining_qty: number } }>(
        "/api/inventory/rma/" + row.id + "/qc-receive", {
          method: "POST", body: JSON.stringify({ ...scan.payload, sellable_qty, damaged_qty, hold_qty, note, request_key: key }),
        });
      saved(row.return_no + " 已登记 " + total + " 件，剩余待收 " + result.return_order.remaining_qty + " 件");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally { setBusy(false); }
  }

  return <AccessibleModal title={"退货包裹质检过账 · " + row.return_no} maxWidth="max-w-md"
    subtitle={row.sku_code + " · 待收 " + limit + " 件，未填项按 0 件计算"}
    onClose={() => { if (!busy) close(); }}
    footer={<><Button variant="outline" disabled={busy} onClick={close}>取消</Button>
      <Button disabled={!valid || !scan.valid || busy} onClick={() => void save()}>确认质检入库</Button></>}>
    <div className="grid grid-cols-3 gap-3 text-sm">
      {["良品可售", "次品隔离", "待检复核"].map((label, i) =>
        <label key={label}>{label}<input placeholder="0" inputMode="numeric" className={erpInputClass}
          value={counts[i]} disabled={busy} onChange={e => { scan.clear(); setCounts(counts.map((v,j) => i === j ? e.target.value : v)); }}/></label>)}
    </div>
    <p role="status" className="my-3 text-sm">{valid ? "本次实收 " + total + " 件" : "请填写 1 至 " + limit + " 件实收数量"}，待检品暂不计入可退金额。</p>
    <ReturnScanFields scan={scan} busy={busy}/>
    <label className="text-sm">质检备注<input className={erpInputClass} maxLength={255} value={note} onChange={e => setNote(e.target.value)}/></label>
    {error && <p role="alert" className="text-rose-700">{error}</p>}
  </AccessibleModal>;
}
