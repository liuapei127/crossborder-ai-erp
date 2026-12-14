import { useState, type FormEvent } from "react";
import { apiFetch } from "@/lib/api";
import { Button } from "@/components/ui/primitives";
import { Modal, ErrorBox, inputClass, errorText } from "./ui";

export interface ReasonAction { title: string; path: string; description: string }
export function ReasonDialog({ action, onClose, onDone }: { action: ReasonAction; onClose: () => void; onDone: () => void }) {
  const [reason, setReason] = useState(""), [busy, setBusy] = useState(false), [error, setError] = useState<string | null>(null);
  async function submit(e: FormEvent) {
    e.preventDefault(); if (!reason.trim()) return;
    setBusy(true); setError(null);
    try { await apiFetch(action.path, { method: "POST", body: JSON.stringify({ reason: reason.trim() }) }); onDone(); }
    catch (e) { setError(errorText(e)); } finally { setBusy(false); }
  }
  return <Modal title={action.title} onClose={onClose}><form onSubmit={submit} className="space-y-4"><p className="text-sm text-slate-500">{action.description}</p>{error && <ErrorBox>{error}</ErrorBox>}<label className="block space-y-2 text-xs text-slate-600">处理原因 *<textarea aria-label="处理原因" required maxLength={255} className={`${inputClass} h-28 py-2`} value={reason} onChange={e => setReason(e.target.value)} placeholder="请填写原因，将保留审计记录" /></label><div className="flex justify-end gap-2"><Button type="button" variant="outline" onClick={onClose}>返回</Button><Button type="submit" disabled={busy || !reason.trim()}>{busy ? "提交中…" : "确认处理"}</Button></div></form></Modal>;
}
