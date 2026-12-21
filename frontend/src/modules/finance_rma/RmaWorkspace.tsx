import {ProductThumb} from '@/modules/catalog/ProductThumb';
import { AgentDialog } from "@/components/ai/AgentDialog";
import { LabelRegistration } from "../inventory/ReturnLabels";
import { ReturnInspection } from "../inventory/ReturnInspection";
import { ResponsiveTable } from "@/components/ui/ResponsiveTable";
import { useRef } from "react";
import { Inbox, ShieldAlert, Package, MessageSquareText } from "lucide-react";
import { DataState, Overview, Head, ChartCard, Plot, Ring } from "@/components/ui/Workspace";
import { useCallback, useEffect, useState } from "react";
import {
  AlertCircle,
  CheckCircle2,
  Link2,
  Plus,
  ShieldCheck,
  Star,
} from "lucide-react";
import {
  apiFetch,
  fmtMoney,
  type DeepLinkTarget,
  type UserProfile,
} from "@/lib/api";
import {
  AccessibleModal,
  Badge,
  Button,
  Card,
  CardContent,
  CardHeader,
  CopyCode,
  CsvExportButton,
  SubTabs,
  erpInputClass,
  erpSelectClass,
} from "@/components/ui/primitives";
import { ReturnInsights } from "./ReturnInsights";

type RmaTab = "messages" | "feedback" | "templates" | "returns" | "refunds" | "tickets" | "reviews";
type EvidenceTarget = { id: string; refund_no: string; amount: number; currency: string; reason?: string };

const REASON_LABELS: Record<string, string> = {
  size_mismatch: "尺寸不符 (size_mismatch)",
  quality_defect: "质量瑕疵 (quality_defect)",
  packaging_damaged: "外箱破损 (packaging_damaged)",
  not_as_described: "与描述不符 (not_as_described)",
  buyer_remorse: "买家无理由退回 (buyer_remorse)",
  unclassified: "待归类原因",
};

export function RmaWorkspace({
  userVersion,
  profile,
  deepLink,
}: {
  userVersion: number;
  profile?: UserProfile | null;
  deepLink?: DeepLinkTarget | null;
}) {
  const canOps = !profile || profile.role === "admin" || profile.allowed_actions.includes("ops");
  const canRefund = !profile || profile.role === "admin" || profile.allowed_actions.includes("refund");
  const canDecideRefund =
    canRefund || Boolean(profile?.allowed_actions.includes("final"));
  const canApply = canOps || canRefund;
  const canWarehouseQc = (row: any) => profile?.role === "admin" || !!profile && profile.allowed_actions.includes("stock") &&
    (profile.allowed_warehouse_ids.includes("*") || profile.allowed_warehouse_ids.includes(row.warehouse_id || "wh-sz-cn"));
  const [qcRow, setQcRow] = useState<any>(null);
  const [labelRow,setLabelRow] = useState<{id:string;return_no:string}|null>(null);
  useEffect(()=>{setLabelRow(null); setQcRow(null);},[userVersion]);
  const [retError, setRetError] = useState("");
  const [retBusy, setRetBusy] = useState(false);
  const returnRequest = useRef(0);

  const [tab, setTab] = useState<RmaTab>(profile?.role==="finance"?"refunds":"tickets");
  const [overview, setOverview] = useState<any | null>(null);
  const [returns, setReturns] = useState<any[]>([]);
  const [refunds, setRefunds] = useState<any[]>([]);
  const [refundPolicies, setRefundPolicies] = useState<Record<string, string>>({});
  const [tickets, setTickets] = useState<any[]>([]);
  const [reviews, setReviews] = useState<any[]>([]);
  const [orders, setOrders] = useState<any[]>([]);

  const [analysisOpen, setAnalysisOpen] = useState(false);
  const [ready, setReady] = useState(false);
  const [loading, setLoading] = useState(true);
  const [notice, setNotice] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const [newReturnOpen, setNewReturnOpen] = useState(false);
  const [retForm, setRetForm] = useState({
    order_id: "",
    sku_id: "",
    requested_qty: "1",
    reason_category: "size_mismatch",
    customer_comment: "桌面隔层尺寸偏窄，申请退货",
  });
  const [retSummary, setRetSummary] = useState<any | null>(null);

  // DESIGN.md Refund Modal State
  const [refundForm, setRefundForm] = useState<"new" | EvidenceTarget | null>(null);
  const evidenceTarget = refundForm && refundForm !== "new" ? refundForm : null;
  const [rfOrderId, setRfOrderId] = useState("");
  const [rfSummary, setRfSummary] = useState<any | null>(null);
  const [rfType, setRfType] = useState<"return_refund" | "refund_only_exception">("refund_only_exception");
  const [rfReturnId, setRfReturnId] = useState("");
  const [rfSkuId, setRfSkuId] = useState("");
  const [rfAmount, setRfAmount] = useState("");
  const [rfReason, setRfReason] = useState("");
  const [rfProof,setRfProof]=useState("");
  const [policy,setPolicy]=useState("");
  const [rfRequestKey, setRfRequestKey] = useState("");
  const refundRequest = useRef(0);
  const [rfSubmitting, setRfSubmitting] = useState(false);
  const [rfFieldErr, setRfFieldErr] = useState<string | null>(null);

  const [bindingTicket, setBindingTicket] = useState<any | null>(null);
  const [bindOrderId, setBindOrderId] = useState("");

  const canSales = !profile || profile.allowed_modules.includes("sales");

  const loadAll = useCallback(async () => {
    setLoading(true);
    setErr(null);
    try {
      const [ovRes, retRes, refRes, tktRes, revRes, ordRes] = await Promise.all([
        apiFetch<any>("/api/finance-rma/aftersales-overview"),
        apiFetch<{ items: any[]; orders?: any[] }>("/api/finance-rma/returns"),
        apiFetch<{ items: any[]; policies: Record<string, string> }>("/api/finance-rma/refunds"),
        apiFetch<{ items: any[] }>("/api/finance-rma/tickets"),
        apiFetch<{ items: any[] }>("/api/finance-rma/reviews"),
        canSales
          ? apiFetch<{ items: any[] }>("/api/sales-ads/orders?limit=40").catch(() => ({ items: [] }))
          : Promise.resolve({ items: [] }),
      ]);
      setOverview(ovRes);
      setReturns(retRes.items || []);
      setRefunds(refRes.items || []);
      setRefundPolicies(refRes.policies ?? {});
      setTickets(tktRes.items || []);
      setReviews(revRes.items || []);
      const allOrders = new Map((ordRes.items || []).map(o => [o.id, o]));
      for (const o of retRes.orders || []) allOrders.set(o.id, { ...allOrders.get(o.id), ...o });
      setOrders(Array.from(allOrders.values()));
      setReady(true);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [canSales]);

  useEffect(() => {
    setAnalysisOpen(false);
    void loadAll();
  }, [loadAll, userVersion]);

  useEffect(() => {
    if (!deepLink || deepLink.module !== "rma") return;
    if (deepLink.refId?.startsWith("TKT-")) {
      setQueue("");
      setTab("tickets");
    }
    else if (deepLink.tab === "reviews") setTab("reviews");
    else if (deepLink.tab === "refunds" || deepLink.refId?.startsWith("RF-") || deepLink.refId?.startsWith("rf-")) setTab("refunds");
    else if (deepLink.tab === "returns" || deepLink.refId?.startsWith("RMA-")) setTab("returns");
  }, [deepLink]);

  useEffect(()=>{
    if(deepLink?.module!=="rma" || !deepLink.refId || !/^(RF-|RMA-|REV-)/.test(deepLink.refId))return;
    const target=document.getElementById("rma-ref-"+deepLink.refId);
    if(!target)return;
    target.scrollIntoView({block:"center"});
    const highlight=target.animate([{backgroundColor:"#d1fae5"},{backgroundColor:"transparent"}],{duration:2800});
    return ()=>highlight.cancel();
  },[deepLink,refunds,returns,reviews,tab]);

  function availableSkus(items: any[]) {
    const bySku = new Map<string, {sku_id: string; sku_code: string; returnable_qty: number}>();
    for (const line of items) {
      if (line.returnable_qty <= 0) continue;
      const existing = bySku.get(line.sku_id);
      if (existing) existing.returnable_qty += line.returnable_qty;
      else bySku.set(line.sku_id, { ...line });
    }
    return Array.from(bySku.values());
  }

  const returnChoices = availableSkus(retSummary?.items ?? []);
  const retLine = returnChoices.find(i => i.sku_id === retForm.sku_id);
  const retQty = Number(retForm.requested_qty);
  const validReturn = retLine && retSummary?.order_id === retForm.order_id &&
    Number.isInteger(retQty) && retQty > 0 && retQty <= retLine.returnable_qty;

  async function loadOrderRefundable(orderId: string, forReturn = false, returnId = "") {
    const request = forReturn ? returnRequest : refundRequest;
    const version = ++request.current;
    if (forReturn) {
      setRetSummary(null);
      setRetError("");
      setRetForm(prev => ({ ...prev, order_id: orderId, sku_id: "", requested_qty: "1" }));
    } else {
      setRfOrderId(orderId);
      setRfReturnId(returnId);
      setRfSummary(null);
      setRfSkuId("");
      setRfProof("");
      setPolicy("");
      setRfReason("");
      setRfAmount("");
      setRfFieldErr(null);
    }
    try {
      if (!orderId) throw new Error("暂无可申请的已发货订单");
      const sum = await apiFetch<any>(`/api/finance-rma/orders/${orderId}/refundable-summary`);
      if (version !== request.current) return;
      if (sum.order_id !== orderId || (returnId && sum.return_limits?.[returnId] == null))
        throw new Error("原订单或退货单状态已变更，请刷新后重试");
      if (forReturn) {
        const first = availableSkus(sum.items)[0];
        setRetSummary(sum);
        setRetForm(prev => ({ ...prev, sku_id: first?.sku_id || "" }));
      } else {
        setRfSummary(sum);
        setRfSkuId(sum.items.find((i: any) => i.shipped_qty > 0)?.sku_id || "");
        const limit = Number(returnId ? sum.return_limits[returnId] : sum.remaining_refundable);
        setRfAmount(limit.toFixed(2));
        if (!limit) setRfFieldErr("当前没有可用退款额度，请核对质检结果及已退、在审金额");
        setRfRequestKey(`rf-${crypto.randomUUID()}`);
      }
    } catch (e) {
      if (version !== request.current) return;
      const message = e instanceof Error ? e.message : String(e);
      if (forReturn) setRetError(message);
      else setRfFieldErr(message);
    }
  }

  async function handleCreateReturn() {
    if (!validReturn || retBusy) return;
    setRetBusy(true);
    setRetError("");
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>("/api/finance-rma/returns", {
        method: "POST",
        body: JSON.stringify({
          order_id: retForm.order_id,
          sku_id: retForm.sku_id,
          requested_qty: Number(retForm.requested_qty),
          reason_category: retForm.reason_category,
          customer_comment: retForm.customer_comment,
        }),
      });
      setNewReturnOpen(false);
      setNotice(`已发起退货申请单 ${res.return_no}`);
      await loadAll();
    } catch (e) {
      setRetError(e instanceof Error ? e.message : String(e));
    } finally {
      setRetBusy(false);
    }
  }

  async function handleAuthorizeReturn(retId: string) {
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>(`/api/finance-rma/returns/${retId}/authorize`, { method: "POST" });
      setNotice(`退货单 ${res.return_no} 已审批授权，已自动推送仓库主管待清点交接项`);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }


  function openEvidenceForm(refund: EvidenceTarget) {
    refundRequest.current += 1;
    setRfSummary(null);
    setRfType("refund_only_exception");
    setRfFieldErr(null);
    setRfProof("");
    setPolicy("");
    setRfReason("");
    setRefundForm(refund);
  }

  const evidenceMissing = rfType === "refund_only_exception" &&
    (!refundPolicies[policy] || !rfProof.trim() || !rfReason.trim());

  async function handleSubmitRefund() {
    if ((!evidenceTarget && !refundReady) || rfSubmitting) return;
    const amt = Number(rfAmount);
    const remaining = remainingAmt;
    if (!evidenceTarget && (!Number.isFinite(amt) || amt <= 0)) {
      setRfFieldErr("请输入大于 0 的有效退款金额");
      return;
    }
    if (!evidenceTarget && amt > remaining + 1e-6) {
      setRfFieldErr(
        `超出可退余额 ${rfSummary.currency} ${(amt - remaining).toFixed(2)}，最多可退 ${rfSummary.currency} ${remaining.toFixed(2)}`,
      );
      return;
    }
    if (evidenceMissing) {
      setRfFieldErr("请选择仅退款政策，并填写凭证和批准理由");
      return;
    }
    setRfSubmitting(true);
    setRfFieldErr(null);
    try {
      const evidence = { policy_code: policy, proof: rfProof.trim(), reason: rfReason.trim() };
      const endpoint = evidenceTarget ? `/api/finance-rma/refunds/${evidenceTarget.id}/evidence` : "/api/finance-rma/refunds";
      const res = await apiFetch<{ refund_no: string }>(endpoint, {
        method: "POST",
        body: JSON.stringify(evidenceTarget ? evidence : {
          order_id: rfOrderId,
          ...(rfType === "refund_only_exception" ? { sku_id: rfSkuId } : {}),
          refund_type: rfType,
          return_id: rfType === "return_refund" ? rfReturnId || null : null,
          amount: amt,
          currency: rfSummary.currency,
          ...(rfType === "refund_only_exception" ? evidence : { reason: rfReason.trim() }),
          request_key: rfRequestKey.trim(),
        }),
      });
      setRefundForm(null);
      setNotice(evidenceTarget
        ? `退款单 ${res.refund_no} 已补证，原金额不变，等待重新审批`
        : `退款审批单 ${res.refund_no} 已提交（在审占额已实时锁定，防止并发超额退款）`);
      setTab("refunds");
      await loadAll();
    } catch (e) {
      setRfFieldErr(e instanceof Error ? e.message : String(e));
    } finally {
      setRfSubmitting(false);
    }
  }

  async function handleRefundDecision(rfId: string, approved: boolean) {
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>(`/api/finance-rma/refunds/${rfId}/decide`, {
        method: "POST",
        body: JSON.stringify({ approved }),
      });
      setNotice(
        approved
          ? `退款单 ${res.refund_no} 已审批通过，待财务确认模拟退款过账`
          : `退款单 ${res.refund_no} 已驳回，原订单在审占额已释放恢复`,
      );
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleConfirmRefund(rfId: string) {
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>(`/api/finance-rma/refunds/${rfId}/confirm`, { method: "POST" });
      setNotice(
        res.idempotent_replay
          ? `退款单 ${res.refund_no} 已入账（幂等重放保护，未重复写入资金流水）`
          : `退款单 ${res.refund_no} 已确认模拟退款并单次记入财务流水，SKU 贡献利润已同步扣减`,
      );
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleBindTicketOrder() {
    if (!bindingTicket || !bindOrderId) return;
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>(`/api/finance-rma/tickets/${bindingTicket.id}/bind-order`, {
        method: "POST",
        body: JSON.stringify({ order_id: bindOrderId }),
      });
      setBindingTicket(null);
      setNotice(`无单包裹工单 ${res.ticket_no} 已成功绑定订单`);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleResolveTicket(ticketId: string) {
    setErr(null);
    setNotice(null);
    try {
      const res = await apiFetch<any>(`/api/finance-rma/tickets/${ticketId}/resolve`, { method: "POST" });
      setNotice(`客服工单 ${res.ticket_no} 已办结，顶栏对应待办已同步消解`);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  const reasonCounts = (overview?.reason_counts || {}) as Record<string, number>;
  const statusCounts = (overview?.status_counts || {}) as Record<string, number>;

  const shippedOrders = orders.filter((o) => ["partially_shipped", "shipped", "delivered"].includes(o.status));
  const openTicketsCount = tickets.filter((t) => t.status !== "resolved").length;

  // Live over-refund validation per DESIGN.md
  const typedAmt = Number(rfAmount);
  const linkedReturn = returns.find(r => r.id === rfReturnId && r.order_id === rfOrderId && r.status === "received");
  const remainingAmt = Number((rfType === "return_refund"
    ? rfSummary?.return_limits?.[rfReturnId] : rfSummary?.remaining_refundable) ?? 0);
  const refundReady = rfSummary?.order_id === rfOrderId && remainingAmt > 0 &&
    (rfType === "return_refund" ? !!linkedReturn : !!rfSkuId);
  const overDiff = Number.isFinite(typedAmt) && rfSummary ? typedAmt - remainingAmt : 0;

  const [inbox,setInbox]=useState(false);
  const [draft,setDraft]=useState("");
  const [language,setLanguage]=useState("en");
  const [selected,select]=useState("");
  const [queue,setQueue]=useState("");
  const [stats,setStats]=useState(false);
  const [saving,setSaving]=useState(false);
  const [mail,setMail]=useState({kind:"mail",store_id:"",subject:"",customer_message:""});
  const [stores,setStores]=useState<any[]>([]);
  useEffect(()=>{
    let current = true;
    setStores([]);
    if(canOps) apiFetch<{items:any[]}>("/api/catalog/stores")
      .then(d=>{if(current) setStores(d.items)})
      .catch(e=>{if(current) setErr(e.message)});
    return ()=>{current=false};
  },[canOps,userVersion]);
  const feedback=tickets.filter(t=>t.ticket_no.startsWith("TKT-FB-"));
  const ticketsShown=(tab==="feedback"?feedback:tickets).filter(t=>!queue||t.status===queue);
  const active=ticketsShown.find(t=>t.id===selected)||ticketsShown[0];
  useEffect(()=>{setDraft(active?.ai_reply_draft||"")},[active?.id,active?.ai_reply_draft]);
  useEffect(()=>{
    if (deepLink?.refId?.startsWith("TKT-")) {
      select(tickets.find(t => t.ticket_no === deepLink.refId)?.id || "");
      document.getElementById("rma-ref-" + deepLink.refId)?.scrollIntoView({block:"center"});
    }
  },[tickets,deepLink]);
  const reasons=Object.entries(reasonCounts).sort((a,b)=>b[1]-a[1]);
  const reasonTotal=reasons.reduce((n,[,v])=>n+v,0);
  const names:Record<string,string>={open:"跟进中",evidence_pending:"待取证",authorized:"待收货",received:"已收货",inspected:"已质检",resolved:"已办结",requested:"已申请"};
  const statusSlices=Object.entries(statusCounts).map(([k,value])=>({label:names[k]||k,value}));
  const templates:Record<string,string[]>={en:["Thank you for reaching out. Could you confirm your order number?","We are checking the shipment and will update you shortly."],zh:["感谢来信，请提供订单号便于核实。","我们正在核实发货进度，会尽快回复。"],de:["Vielen Dank. Bitte teilen Sie uns Ihre Bestellnummer mit.","Wir prüfen den Versandstatus und melden uns bei Ihnen."]};
  async function saveMessage(reply:boolean){
    setSaving(true); setErr(null);
    try{
      const saved=await apiFetch<any>("/api/finance-rma/tickets"+(reply?"/"+active.id+"/reply-draft":""),{method:"POST",body:JSON.stringify(reply?{text:draft}:mail)});
      setNotice(reply?"草稿已保存，未向买家发送":"已收到模拟来信 · "+saved.ticket_no);
      if(!reply){setInbox(false);setQueue("");setTab(mail.kind==="feedback"?"feedback":"tickets");select(saved.id);}
      await loadAll();
    }catch(e){setErr(e instanceof Error?e.message:String(e))}finally{setSaving(false)}
  }
  if (!ready) return <DataState title="售后与客服中心" loading={loading} error={err} retry={loadAll}/>;
  return (
    <div className="v214 rma" aria-busy={loading} data-pane={tab}>
      {loading && <div className="workspace-refresh" role="status">正在更新售后与客服中心…</div>}
      {(tab==="returns"||tab==="refunds")&&<div className="d-pad return-orders">
        <div className="d-head"><div><h3>订单退货 · RMA</h3><p>按包裹受理，仓库质检后由财务核准。展示最近两笔已发订单。</p></div></div>
        <ResponsiveTable><thead><tr><th>订单</th><th>退货进度</th><th>操作</th></tr></thead>
          <tbody>{shippedOrders.filter(o=>["partially_shipped","shipped","delivered"].includes(o.status)).slice(0,2).map(o=>
            <tr key={o.id}><td>{o.order_no}</td><td>{returns.filter(r=>r.order_id===o.id).length||"按批次核对可退数量"}</td>
              <td>{canApply&&<Button size="sm" variant="outline" onClick={()=>{setNewReturnOpen(true);void loadOrderRefundable(o.id,true)}}>申请退货</Button>}</td></tr>)}</tbody>
        </ResponsiveTable>
      </div>}
      <Head title="售后与客服中心">
        <button className="bi-primary" aria-expanded={analysisOpen} onClick={()=>setAnalysisOpen(v=>!v)}>✦ Agent 09 售后洞察</button>
        {canOps&&<button disabled={loading} onClick={()=>{setMail({kind:"mail",store_id:stores[0]?.id||"",subject:"",customer_message:""});setInbox(true)}}>＋ 模拟接收买家来信</button>}
        {canApply&&(
              <Button
                size="sm"
                variant="outline"
                onClick={() => {
                  const defaultOrd = shippedOrders[0];
                  setRfType("refund_only_exception");
                  setRefundForm("new");
                  void loadOrderRefundable(defaultOrd?.id || "");
                }}
              >
                申请仅退款（例外路径）
              </Button>
        )}
      </Head>
      <div className="v-strip">
        {["待处理","待取证","待质检","待退款","商品评论","Feedback"].map((name,i)=><button key={name}
          onClick={()=>{setTab((["tickets","tickets","returns","refunds","reviews","feedback"] as RmaTab[])[i]);setQueue(i===1?"evidence_pending":"")}}>
          {[<Inbox size={15}/>,<ShieldAlert size={15}/>,<Package size={15}/>,null,<MessageSquareText size={15}/>][i]}{name} <b>{[openTicketsCount,statusCounts.evidence_pending??0,returns.filter(r=>r.status==="received"&&!r.qc_by).length,refunds.filter(r=>!["refunded","rejected","confirmed"].includes(r.status)).length,reviews.length,feedback.length][i]}</b>
        </button>)}
        <button className="v-link" onClick={()=>setStats(!stats)}>统计详情 {stats?"⌃":"⌄"}</button>
      </div>
      {stats && <Card>
              <p>1. 普通退货未收货质检前严禁申请退款；次品进入 `damaged` 隔离池，绝不混入可用库存。</p>
              <p>2. 同一张订单的普通退货退款与仅退款共享 `原收 - 已退 - 在审占额` 上限，实时拦截超退。</p>
              <p>3. 财务审批并确认模拟退款后，单次幂等写入资金流水并联动扣减 SKU 贡献利润。</p>
          <CsvExportButton
            filename="rma_returns.csv"
            headers={["退货单号", "订单ID", "SKU", "申请数量", "已收数量", "良品", "次品", "原因分类", "状态"]}
            rows={returns.map((r) => [
              r.return_no,
              r.order_id,
              r.sku_code,
              r.requested_qty,
              r.received_qty,
              r.qc_sellable_qty,
              r.qc_damaged_qty,
              r.reason_category,
              r.status,
            ])}
          />
        <Button variant="outline" onClick={()=>void loadAll()}>刷新</Button>
      </Card>}
      {inbox && <AccessibleModal size="compact" title="模拟接收新买家来信并建单" onClose={()=>setInbox(false)}
        footer={<><Button variant="outline" onClick={()=>setInbox(false)}>取消</Button>
          <Button disabled={saving||!mail.subject.trim()||!mail.customer_message.trim()||!mail.store_id} onClick={()=>void saveMessage(false)}>接收来信</Button></>}>
        <div className="grid gap-4">
          <label><span>快捷演示来信场景</span>
            <select defaultValue="" onChange={e=>{
              const example=e.target.value;
              if(example)setMail({...mail,subject:example==="broken"?"商品破损索赔":"物流咨询",customer_message:example==="broken"?"My item arrived damaged. Can you help?":"Please check the tracking of my order "+(shippedOrders.find(o=>o.store_id===mail.store_id)?.order_no||"")});
            }}><option value="">手工录入</option><option value="broken">场景 A · 无原单破损索赔</option><option value="tracking">场景 B · 已发订单物流咨询</option></select>
          </label>
          <div className="d-note">来信将保存在授权店铺的演示工单中。填写买家提供的订单号后，可在工单中核对并关联原订单。</div><label><span>授权店铺</span><select aria-label="店铺" value={mail.store_id} onChange={e=>setMail({...mail,store_id:e.target.value})}>{stores.map(x=><option value={x.id} key={x.id}>{x.store_code}</option>)}</select></label><label><span>来信类型</span><select aria-label="来信类型" value={mail.kind} onChange={e=>setMail({...mail,kind:e.target.value})}><option value="mail">客服邮件</option><option value="feedback">Feedback</option></select></label><label><span>邮件主题</span><input placeholder="主题" maxLength={200} value={mail.subject} onChange={e=>setMail({...mail,subject:e.target.value})}/></label><label><span>买家原文</span><textarea placeholder="买家留言" maxLength={3000} value={mail.customer_message} onChange={e=>setMail({...mail,customer_message:e.target.value})}/></label>
          {err&&<p role="alert">{err}</p>}
        </div>
      </AccessibleModal>}
      {analysisOpen && !loading && <AgentDialog title="Agent 09 · 售后与退货洞察" scenario="return_insights" onClose={()=>setAnalysisOpen(false)}>
        <div className="v214 rma"><ReturnInsights key={userVersion}
        stores={[...new Set([...stores.map(s=>s.id), ...[...returns,...reviews,...tickets].map(r=>r.store_id)].filter(Boolean))]}
        skus={[...new Set([...returns,...reviews,...tickets].map(r=>r.sku_code).filter(Boolean))]}
        openSource={(source,number)=>{
          setAnalysisOpen(false);
          setQueue("");
          setTab(source==="ticket"?"tickets":source==="review"?"reviews":"returns");
          if(source==="ticket") select(tickets.find(t=>t.ticket_no===number)?.id || "");
          requestAnimationFrame(()=>{
            const target=document.getElementById("rma-ref-"+number);
            target?.scrollIntoView({block:"center"});
            target?.animate([{backgroundColor:"#d1fae5"},{backgroundColor:"transparent"}],{duration:2200});
          });
        }}/></div></AgentDialog>}
      <SubTabs active={tab==="refunds"?"returns":tab} onChange={key=>{setQueue("");setTab(key)}} ariaLabel="售后与客服中心子页签"
        tabs={[{key:"tickets",label:"客服工单与邮件"},{key:"messages",label:"多语言消息中心"},{key:"returns",label:"RMA退货与仅退款"},{key:"reviews",label:"商品评论分析"},{key:"feedback",label:"Feedback管理"},{key:"templates",label:"邮件模板与统计"}]}/>
      {(tab==="tickets"||tab==="reviews")&&<Overview title="退货、客诉与工单统计">
        <div className="vzPair">
        <ChartCard title="退货与客诉原因" sub={"授权范围 · "+reasonTotal+" 条记录 · 每张单据按主因计一次"}>
          <Plot kind="bar" unit="%" labels={["记录占比"]} rows={reasons.map(([k,n],i)=>({name:REASON_LABELS[k]?.split(" (")[0].replace("买家无理由退回","改变主意")||k,v:[n*100/reasonTotal],color:[0,1,3,2,4][i%5],hint:(REASON_LABELS[k]||k)+" · "+n+" 条"}))}/>
          <details className="vzDetail"><summary>查看原因明细</summary>{reasons.map(([k,v])=><p key={k}>{REASON_LABELS[k]||k} · {v} 条</p>)}</details>
        </ChartCard>
        <ChartCard title="工单与 RMA 状态" sub="授权范围 · 按当前状态计数">
          <Ring items={statusSlices} center={String(statusSlices.reduce((n,x)=>n+x.value,0))} caption="条记录"/>
        </ChartCard>
        </div>
      </Overview>}
      {(tab==="returns"||tab==="refunds")&&<div className="d-grid mb-4">
        <button onClick={()=>setTab("returns")}><b>路径 A · 普通退货（RMA 闭环）</b>退货授权 → 仓库质检入库 → 财务审批并确认退款。零实收退货不能退款。</button>
        <button onClick={()=>setTab("refunds")}><b>路径 B · 仅退款（例外路径）</b>保留凭证与政策依据，按原单实收、已退金额和在审占额核算。</button>
      </div>}
      {(tab==="returns"||tab==="refunds")&&<div className="v-row">
        <button className={"v-button "+(tab==="returns"?"active":"")} onClick={()=>setTab("returns")}>退货单管理 (RMA)</button>
        <button className={"v-button "+(tab==="refunds"?"active":"")} onClick={()=>setTab("refunds")}>退款审批与记账</button>
        {canApply&&(
              <Button
                size="sm"
                variant="outline"
                onClick={() => {
                  const firstOrd = shippedOrders.find((o) => o.items?.some((i: any) => i.shipped_qty > 0)) || shippedOrders[0];
                  setNewReturnOpen(true);
                  void loadOrderRefundable(firstOrd?.id || "", true);
                }}
              >
                <Plus className="h-3.5 w-3.5" />
                发起退货申请
              </Button>
        )}
      </div>}

      {err && <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-2.5 text-xs text-rose-800">{err}</div>}
      {notice && (
        <div className="flex items-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-xs text-emerald-800">
          <CheckCircle2 className="h-4 w-4 shrink-0" />
          <span>{notice}</span>
        </div>
      )}

      {tab === "returns" && (
        <Card>
          <CardHeader className="flex items-center justify-between">
            <span className="text-sm font-semibold text-[#171826]">退货单作业台（次品严格隔离，不展示无权禁用按钮）</span>
            <Badge tone="sky">质检入库后方可申请普通退货退款</Badge>
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <ResponsiveTable className="w-full min-w-[820px] text-left text-xs">
              <thead className="bg-slate-50 text-[#64748B]">
                <tr>
                  <th className="px-4 py-2.5">退货单号</th>
                  <th className="px-4 py-2.5">SKU / 退回仓</th>
                  <th className="px-4 py-2.5 text-right">申请 / 已收</th>
                  <th className="px-4 py-2.5 text-right">良品 / 次品隔离</th>
                  <th className="px-4 py-2.5">原因与买家原话</th>
                  <th className="px-4 py-2.5">状态</th>
                  <th className="px-4 py-2.5 text-right">岗位可执行操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {returns.map((r) => (
                  <tr key={r.id} className="hover:bg-slate-50/70">
                    <td className="px-4 py-3">
                      <span id={"rma-ref-"+r.return_no}><CopyCode text={r.return_no} /></span>
                    </td>
                    <td className="px-4 py-3 font-mono">
                      <ProductThumb code={r.sku_code}/>
                      {r.sku_code} <span className="text-[#64748B]">@ {r.warehouse_id || "wh-sz-cn"}</span>
                    </td>
                    <td className="px-4 py-3 text-right tabular-nums">
                      {r.requested_qty} / <b>{r.received_qty}</b>
                    </td>
                    <td className="px-4 py-3 text-right tabular-nums">
                      <span className="text-emerald-700 font-semibold">{r.qc_sellable_qty}</span> /{" "}
                      <span className="text-rose-600 font-semibold">{r.qc_damaged_qty}</span>
                    </td>
                    <td className="px-4 py-3">
                      <Badge tone="amber">{r.reason_category}</Badge>
                      <div className="mt-1 text-[#64748B]">{r.customer_comment}</div>
                    </td>
                    <td className="px-4 py-3">
                      <Badge
                        tone={
                          r.status === "received" ? "emerald" : r.status === "authorized" ? "indigo" : "amber"
                        }
                      >
                        {r.status}
                      </Badge>
                    </td>
                    <td className="px-4 py-3 text-right">
                      <div className="inline-flex items-center gap-1.5">
                        {r.status === "requested" && canOps && (
                          <Button size="sm" variant="outline" onClick={() => void handleAuthorizeReturn(r.id)}>
                            授权退货
                          </Button>
                        )}
                        {canOps && ["authorized","received"].includes(r.status) && r.received_qty < r.requested_qty &&
                          <Button size="sm" variant="outline" onClick={()=>setLabelRow(r)}>
                            {r.return_tracking_no?"更换退件标签":"登记退件标签"}
                          </Button>}
                        {r.hold_qty > 0 && <Badge tone="amber">待复检 {r.hold_qty} 件</Badge>}
                        {["authorized", "received"].includes(r.status) && r.received_qty < r.requested_qty &&
                          (canWarehouseQc(r) ? (
                            <Button size="sm" onClick={() => setQcRow(r)}>
                              质检入库
                            </Button>
                          ) : (
                            <Badge tone="slate">待仓库质检</Badge>
                          ))}
                        {r.status === "received" && canApply && (r.received_qty > r.hold_qty && r.qc_sellable_qty + r.qc_damaged_qty > 0) && (
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => {
                              setRefundForm("new");
                              setRfType("return_refund");
                              void loadOrderRefundable(r.order_id, false, r.id);
                            }}
                          >
                            发起退货退款
                          </Button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </ResponsiveTable>
          </CardContent>
        </Card>
      )}

      {tab === "refunds" && (
        <Card>
          <CardHeader className="flex items-center justify-between">
            <span className="text-sm font-semibold text-[#171826]">退款审批与模拟入账队列（仅展示当前岗位有权执行的操作）</span>
            <Badge tone="indigo">单次幂等写入资金流水</Badge>
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <ResponsiveTable className="w-full min-w-[780px] text-left text-xs">
              <thead className="bg-slate-50 text-[#64748B]">
                <tr>
                  <th className="px-4 py-2.5">退款单号 / 类型</th>
                  <th className="px-4 py-2.5">原订单 / SKU</th>
                  <th className="px-4 py-2.5 text-right">退款金额 (原币)</th>
                  <th className="px-4 py-2.5">原因说明</th>
                  <th className="px-4 py-2.5">状态</th>
                  <th className="px-4 py-2.5 text-right">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {refunds.map((rf) => (
                  <tr key={rf.id} className="hover:bg-slate-50/70">
                    <td className="px-4 py-3">
                      <span id={"rma-ref-"+rf.refund_no}><CopyCode text={rf.refund_no} /></span>
                      <div className="mt-0.5 text-[11px] text-[#64748B]">{rf.refund_type === "cancel_refund" ? "未发货整单取消退款" : rf.refund_type}</div>
                    </td>
                    <td className="px-4 py-3 font-mono">
                      {rf.order_id} · <span className="font-semibold text-indigo-700">{rf.refund_type === "cancel_refund" ? "整单" : rf.sku_code}</span>
                    </td>
                    <td className="px-4 py-3 text-right font-bold text-rose-600 tabular-nums">
                      {fmtMoney(rf.amount, rf.currency)}
                    </td>
                    <td className="max-w-xs break-words px-4 py-3 text-[#64748B]">
                      {rf.policy_code && <div className="font-semibold text-slate-800">{rf.policy_code} · {refundPolicies[rf.policy_code]}</div>}
                      {rf.proof && <div>凭证 · {rf.proof}</div>}
                      {rf.refund_type === "cancel_refund" && ["requested","approved"].includes(rf.status) && <div className="font-medium text-amber-800">已暂停发货，确认退款后取消订单</div>}
                      {rf.reason || (rf.refund_type === "return_refund" ? "退货质检后退款" : "未填写理由")}
                      {rf.evidence_complete === false && ["requested", "approved"].includes(rf.status) &&
                        <div className="mt-1 font-medium text-amber-800">政策或凭证不完整，暂停退款</div>}
                    </td>
                    <td className="px-4 py-3">
                      <Badge
                        tone={
                          rf.status === "refunded"
                            ? "emerald"
                            : rf.status === "rejected"
                              ? "rose"
                              : rf.status === "approved"
                                ? "indigo"
                                : "amber"
                        }
                      >
                        {rf.status}
                      </Badge>
                    </td>
                    <td className="px-4 py-3 text-right">
                      <div className="inline-flex items-center gap-1.5">
                        {rf.can_supplement_evidence === true && (
                          <Button size="sm" onClick={() => openEvidenceForm(rf)}>补充凭证</Button>
                        )}
                        {rf.status === "requested" && canDecideRefund && (
                          <>
                            <Button size="sm" disabled={rf.evidence_complete === false} onClick={() => void handleRefundDecision(rf.id, true)}>
                              <ShieldCheck className="h-3.5 w-3.5" />
                              批准
                            </Button>
                            <Button size="sm" variant="outline" onClick={() => void handleRefundDecision(rf.id, false)}>
                              驳回
                            </Button>
                          </>
                        )}
                        {rf.status === "approved" && canRefund && (
                          <Button size="sm" disabled={rf.evidence_complete === false} onClick={() => void handleConfirmRefund(rf.id)}>
                            确认模拟退款
                          </Button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </ResponsiveTable>
          </CardContent>
        </Card>
      )}

      {tab==="messages"&&<div className="d-note">多语言消息中心（本地模拟）　按授权店铺查看买家来信，选择语言并套用回复模板。请先核对工单与订单，再编辑回复。保存的草稿仅用于内部复核，不会发送到 Amazon 站内信或外部邮箱。</div>}
      {tab==="feedback"&&<>
        <div className="d-note">独立口径声明　卖家店铺 Feedback 与商品评论分别记录。此处仅统计明确标识为店铺反馈的工单。</div>
        <div className="d-chips mt-4">{["","open","evidence_pending","resolved"].map(x=><button key={x} aria-pressed={queue===x} onClick={()=>setQueue(x)}>{names[x]||"全部分类"} ({feedback.filter(f=>!x||f.status===x).length})</button>)}</div>
        <Card><CardHeader>卖家店铺 Feedback</CardHeader><ResponsiveTable><thead><tr><th>反馈编号</th><th>授权店铺</th><th>反馈内容</th><th>处理状态</th><th>操作</th></tr></thead>
          <tbody>{ticketsShown.map(t=><tr key={t.id}><td>{t.ticket_no}</td><td>{t.store_id}</td><td>{t.subject}</td><td>{names[t.status]||t.status}</td><td><button className="v-link" onClick={()=>select(t.id)}>查看反馈</button></td></tr>)}</tbody></ResponsiveTable>
          {!ticketsShown.length&&<p className="d-note mt-3">当前分类暂无店铺反馈。</p>}</Card>
      </>}
      {(["tickets","messages"].includes(tab)||tab==="feedback"&&!!active)&&<div className={tab==="tickets"?"grid gap-3 lg:grid-cols-[232px_minmax(0,1fr)]":"grid gap-3 lg:grid-cols-[320px_minmax(0,1fr)]"}>
        <Card>
          <CardHeader className="flex flex-wrap items-center justify-between gap-1">工单队列
            <select value={queue} aria-label="工单状态" onChange={e=>setQueue(e.target.value)}>
              <option value="">全部工单 ({tickets.length})</option>
              {["open","evidence_pending","resolved"].map(k=><option key={k} value={k}>{names[k]}</option>)}
            </select>
          </CardHeader>
          {ticketsShown.map(t=><button key={t.id} id={'rma-ref-'+t.ticket_no} onClick={()=>select(t.id)} aria-pressed={active?.id===t.id} className="mb-2 grid w-full gap-1 rounded-xl border border-slate-100 p-3 text-left text-xs aria-pressed:border-indigo-400">
            <b className="text-indigo-700">{t.ticket_no}</b>{t.subject}<small>{t.sku_code} · {names[t.status]||t.status}</small>
          </button>)}
          {!ticketsShown.length&&<p>当前没有匹配记录</p>}
        </Card>
        {active&&<Card>
          <CardHeader className="flex flex-wrap items-center justify-between gap-2">
            <div>{active.subject}　<Badge tone="emerald">{names[active.status]||active.status}</Badge>
              <p className="text-xs">{active.ticket_no} · {active.store_id}</p></div>
            {tab!=="messages"&&<Button variant="outline" onClick={()=>setTab("messages")}>多语言会话 ↗</Button>}
          </CardHeader>
          <div className="grid gap-4 border-t border-slate-200 pt-4 sm:grid-cols-[2fr_1fr]">
            <div className="space-y-3">
              <b>买家会话</b><p className="rounded-xl bg-slate-50 p-4">{active.customer_message}</p>
              {tab==="messages"&&<div className="v-row">
                <select aria-label="回复语言" value={language} onChange={e=>setLanguage(e.target.value)}>{Object.keys(templates).map(k=><option key={k}>{k}</option>)}</select>
                {templates[language].map((text,i)=><button className="v-button" key={text} onClick={()=>setDraft(text)}>{i?"物流进度":"索取订单"}</button>)}
              </div>}
              <textarea className="w-full" rows={4} maxLength={3000} aria-label="回复草稿" value={draft} onChange={e=>setDraft(e.target.value)} readOnly={!canOps||active.status==="resolved"}/>
              {canOps&&active.status!=="resolved"&&<Button disabled={saving||!draft.trim()} onClick={()=>void saveMessage(true)}>保存回复草稿</Button>}
            </div>
            <aside className="space-y-3 border-l border-slate-100 pl-4">
              <b>关联订单</b><p>{orders.find(o=>o.id===active.order_id)?.order_no||active.order_id||"无单包裹待取证"}</p>
              <p>{active.sku_code}</p>
              {[active].map(t=><div key={t.id}>
                {canOps && t.status !== "resolved" && (
                  <div className="flex items-center gap-2">
                    {!t.order_id && (
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => {
                          const storeOrders = orders.filter((o) => o.store_id === t.store_id);
                          setBindingTicket(t);
                          setBindOrderId(storeOrders[0]?.id || "");
                        }}
                      >
                        <Link2 className="h-3.5 w-3.5" />
                        绑定关联订单
                      </Button>
                    )}
                    <Button size="sm" onClick={() => void handleResolveTicket(t.id)}>
                      办结工单
                    </Button>
                  </div>
                )}
              </div>)}
            </aside>
          </div>
        </Card>}
      </div>}
      {tab==="templates"&&<>
        <div className="d-note">统计区间　当前授权店铺的工单记录按会话去重，已办结与待处理分别统计。模板只用于草稿，客服核实订单、物流和退款信息后方可使用。</div>
        <div className="d-grid mt-4">{[["工单总量（会话去重）",tickets.length],["待处理",openTicketsCount],["待取证",tickets.filter(t=>t.status==="evidence_pending").length],["已办结",tickets.length-openTicketsCount]].map(([k,v])=><div key={k}>{k}<strong>{v}</strong></div>)}</div>
        <div className="grid gap-3 md:grid-cols-2 mb-4">
        <Card><CardHeader>积压问题类型分布</CardHeader>{statusSlices.map(r=><p key={r.label}>{r.label}　{r.value}</p>)}</Card>
        <Card><CardHeader>会话防重核验明细</CardHeader><ResponsiveTable><thead><tr><th>工单号</th><th>授权店铺</th><th>状态</th></tr></thead><tbody>{tickets.map(t=><tr key={t.id}><td>{t.ticket_no}</td><td>{t.store_id}</td><td>{names[t.status]||t.status}</td></tr>)}</tbody></ResponsiveTable></Card></div><Card>
        <CardHeader>邮件模板与统计 · 已办结 {tickets.length-openTicketsCount} / {tickets.length}</CardHeader>
        {Object.entries(templates).map(([lang,lines])=><div key={lang} className="border-t border-slate-200 py-3"><b>{lang}</b>
          {lines.map(t=><p className="my-2" key={t}>{t}　<button className="v-link" onClick={()=>{setDraft(t);setLanguage(lang);setTab("messages")}}>使用模板</button></p>)}
        </div>)}
        </Card></>}
      {tab === "reviews" && (
        <Card>
          <CardHeader>
            <span className="text-sm font-semibold text-[#171826]">授权站点商品评价监控</span>
          </CardHeader>
          <CardContent className="space-y-2.5 text-xs">
            {reviews.map((r) => (
              <div key={r.id} id={"rma-ref-"+r.review_no} className="rounded-xl border border-slate-200 p-3.5">
                <div className="flex items-center gap-2">
                  <CopyCode text={r.review_no} />
                  <Badge tone={r.rating <= 2 ? "rose" : "emerald"}>
                    <Star className="mr-0.5 inline h-3 w-3" />
                    {r.rating} 星 · {r.topic}
                  </Badge>
                  <span className="font-mono font-semibold text-indigo-700">{r.sku_code}</span>
                </div>
                <p className="mt-1.5 text-slate-700">{r.content}</p>
              </div>
            ))}
          </CardContent>
        </Card>
      )}

      {/* DESIGN.md Specification Refund Application Modal */}
      {refundForm && (
        <AccessibleModal
          title={evidenceTarget ? "补充仅退款凭证" : rfType==="refund_only_exception"?"申请仅退款（例外路径 · 独立于普通退货）":"普通退货退款 · 关联已质检 RMA"}
          onClose={() => { if (!rfSubmitting) setRefundForm(null); }} size="refund"
          footer={<><Button variant="outline" disabled={rfSubmitting} onClick={()=>setRefundForm(null)}>取消</Button>
            <Button disabled={rfSubmitting || evidenceMissing || (!evidenceTarget && (!refundReady || !(typedAmt > 0) || !/^\d+(\.\d{1,2})?$/.test(rfAmount) || overDiff > 1e-6))}
              onClick={()=>void handleSubmitRefund()}>
              {rfSubmitting ? "提交中…" : evidenceTarget ? "补证并重新送审" : rfType==="refund_only_exception"?"提交仅退款例外审批":"提交退货退款审批"}</Button></>}>
          <div className="d-refund">
            {evidenceTarget ? (
              <div className="d-note break-words">
                <b>{evidenceTarget.refund_no} · {fmtMoney(evidenceTarget.amount, evidenceTarget.currency)}</b>
                {evidenceTarget.reason && <p>原始记录　{evidenceTarget.reason}</p>}
                <p>保留原单金额和在审占额。补证后须重新审批，原审批结果失效。</p>
              </div>
            ) : <>
            <div className="d-note"><b>路径声明　</b>{rfType==="refund_only_exception"?"本入口仅受理仅退款例外，不会放开普通零实收退货的拦截规则。提交后须经财务或管理员批准，方可确认模拟退款。":"普通退货退款必须关联已质检入库的退货单。"}实时核算剩余可退额度。</div>
            <label><span>退款类型（强制锁定）</span><input disabled value={rfType==="refund_only_exception"?"仅退款 · 例外路径（不退回实物）":"普通退货退款"}/></label>
            <label><span>关联已发订单（仅限已发货授权订单）</span>
              {rfType === "return_refund" ?
                <input readOnly value={rfSummary ? `${rfSummary.order_no} · ${rfSummary.store_code} · 实收 ${fmtMoney(rfSummary.paid_amount, rfSummary.currency)}` : "等待原单核对"} /> :
              <select
                value={rfOrderId}
                onChange={(e) => void loadOrderRefundable(e.target.value, false)}
                className={`${erpSelectClass} w-full`}
              >
                {shippedOrders.map((o) => (
                  <option key={o.id} value={o.id}>
                    {o.order_no} · {o.store_code} · 实收 {fmtMoney(o.total_amount, o.currency)}
                  </option>
                ))}
              </select>}
            </label>

            {rfType === "refund_only_exception" && rfSummary && (
              <label><span>退款商品</span>
                <select value={rfSkuId} onChange={e => setRfSkuId(e.target.value)}>
                  {rfSummary.items.filter((i: any) => i.shipped_qty > 0).map((i: any) =>
                    <option key={i.order_item_id} value={i.sku_id}>{i.sku_code} · 已发 {i.shipped_qty} 件</option>)}
                </select>
              </label>)}
            {rfSummary && (
              <div className="d-balance"><div><b>{rfSummary.store_code} · 订单剩余可退</b><strong>{fmtMoney(rfSummary.remaining_refundable,rfSummary.currency)}</strong></div>
                <div><span>原收 {fmtMoney(rfSummary.paid_amount,rfSummary.currency)}</span><span>已退 {fmtMoney(rfSummary.refunded_amount,rfSummary.currency)}</span><span>在审占额 {fmtMoney(rfSummary.pending_hold_amount,rfSummary.currency)}</span></div>
              </div>)}
            </>}
            {rfType==="refund_only_exception"&&<label><span>公司仅退款政策条款（必选）</span>
              <select required value={policy} onChange={e=>setPolicy(e.target.value)}>
                <option value="">{Object.keys(refundPolicies).length ? "请选择适用的政策条款" : "未加载到退款政策，请刷新"}</option>
                {Object.entries(refundPolicies).map(([code, label]) =>
                  <option key={code} value={code}>{code} · {label}</option>)}
              </select>
              {refundPolicies[policy] && <small className="mt-1 block text-slate-600 sm:hidden">{refundPolicies[policy]}</small>}
            </label>}
            {rfType === "return_refund" && (
              <label className="block space-y-1">
                <span className="font-semibold text-slate-700">关联已质检入库退货单 *</span>
                <input readOnly value={linkedReturn?.return_no || "未获取"} />
                {rfSummary && <small>本次最多可退 {fmtMoney(remainingAmt, rfSummary.currency)}，已扣除待检件及已退、在审金额</small>}
              </label>
            )}

            <div className="d-fields">
              {!evidenceTarget && <label className="space-y-1">
                <span className="font-semibold text-slate-700">
                  {rfType==="refund_only_exception"?"仅退款金额（已扣除普通退款、仅退款及在审占额）":"申请退款金额"}
                </span>
                <input
                  type="number"
                  step="0.01"
                  value={rfAmount}
                  onChange={(e) => {
                    setRfAmount(e.target.value);
                    setRfFieldErr(null);
                  }}
                  className={erpInputClass}
                />
              </label>}
              {rfType==="refund_only_exception"&&<label className={evidenceTarget ? "col-span-full" : ""}><span>凭证编号 / 附件引用（必填）</span><input value={rfProof} maxLength={120} onChange={e=>setRfProof(e.target.value)}/></label>}
            </div>

            {overDiff > 1e-6 && rfSummary && (
              <div role="alert" className="flex items-center gap-1.5 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-rose-700 font-medium tabular-nums">
                <AlertCircle className="h-4 w-4 shrink-0" />
                <span>
                  超出可退余额 {rfSummary.currency} {overDiff.toFixed(2)}，最多可退 {rfSummary.currency}{" "}
                  {remainingAmt.toFixed(2)}
                </span>
              </div>
            )}

            {rfFieldErr && (
              <div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-rose-800">
                {rfFieldErr}
              </div>
            )}

            <label className="block space-y-1">
              <span>批准理由说明 {rfType==="refund_only_exception"?"（必填）":""}</span>
              <textarea
                rows={2}
                value={rfReason}
                onChange={(e) => setRfReason(e.target.value)}
                placeholder="记录客诉证据编号或补偿协商说明..."
                className="w-full rounded-lg border border-slate-300 p-2.5 text-xs outline-none focus:border-indigo-500"
              />
            </label>

          </div>
        </AccessibleModal>
      )}

      {labelRow && <LabelRegistration row={labelRow} close={()=>setLabelRow(null)}
        saved={message=>{setLabelRow(null);setNotice(message);void loadAll();}}/>}
      {qcRow && <ReturnInspection row={qcRow} close={() => setQcRow(null)}
        saved={message => { setQcRow(null); setNotice(message); void loadAll(); }} />}

      {/* New Return Modal */}
      {newReturnOpen && (
        <AccessibleModal footer={<>
<Button variant="outline" onClick={() => setNewReturnOpen(false)}>
                取消
              </Button>
              <Button disabled={!validReturn || retBusy} onClick={() => void handleCreateReturn()}>提交退货申请</Button>
          </>} title="发起买家退货申请 (RMA)" onClose={() => { if (!retBusy) setNewReturnOpen(false); }} maxWidth="max-w-md">
          <div className="space-y-3 text-xs">
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">已发货订单 *</span>
              <select
                disabled={retBusy} value={retForm.order_id}
                onChange={(e) => void loadOrderRefundable(e.target.value, true)}
                className={`${erpSelectClass} w-full`}
              >
                {shippedOrders.map((o) => (
                  <option key={o.id} value={o.id}>
                    {o.order_no} ({o.status})
                  </option>
                ))}
              </select>
            </label>
            {retError && <p role="alert" className="text-rose-700">{retError}</p>}
            {returnChoices.length > 0 ? (
              <label className="block space-y-1">
                <span>可退商品 *</span>
                <select disabled={retBusy} value={retForm.sku_id} className={`${erpSelectClass} w-full`}
                  onChange={e => setRetForm({ ...retForm, sku_id: e.target.value, requested_qty: "1" })}>
                  {returnChoices.map(i => <option key={i.sku_id} value={i.sku_id}>
                    {i.sku_code} · 剩余可退 {i.returnable_qty} 件
                  </option>)}
                </select>
              </label>
            ) : retSummary && <p>此订单暂无可退商品</p>}
            <div className="grid grid-cols-2 gap-2">
              <label className="space-y-1">
                <span className="font-medium text-slate-700">退货数量 *</span>
                <input
                  type="number"
                  min="1"
                  max={retLine?.returnable_qty} value={retForm.requested_qty}
                  onChange={(e) => setRetForm({ ...retForm, requested_qty: e.target.value })}
                  className={erpInputClass}
                />
              </label>
              <label className="space-y-1">
                <span className="font-medium text-slate-700">原因分类</span>
                <select
                  value={retForm.reason_category}
                  onChange={(e) => setRetForm({ ...retForm, reason_category: e.target.value })}
                  className={`${erpSelectClass} w-full`}
                >
                  {Object.entries(REASON_LABELS).map(([k, v]) => (
                    <option key={k} value={k}>
                      {v}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">买家退货描述</span>
              <input
                value={retForm.customer_comment}
                onChange={(e) => setRetForm({ ...retForm, customer_comment: e.target.value })}
                className={erpInputClass}
              />
            </label>

            <div className="d-note"><b>✦ Agent 09 · {retLine?.sku_code} 退货核对</b>
              <div className="grid grid-cols-[86px_1fr] gap-y-2 mt-3">
              <b>依据</b><span>原订单当前可退 {retLine?.returnable_qty??"—"} 件。</span>
              <b>建议</b><span>核对照片、商品规格及退货条件，由运营确认。</span>
              <b>缺失信息</b><span>未核实照片或规格前暂不承诺退款。</span>
              <b>待确认人</b><span>售后运营</span></div></div>
          </div>
        </AccessibleModal>
      )}

      {/* Bind Ticket Modal */}
      {bindingTicket && (
        <AccessibleModal footer={<>
<Button variant="outline" onClick={() => setBindingTicket(null)}>
                取消
              </Button>
              <Button onClick={() => void handleBindTicketOrder()}>确认绑定</Button>
          </>}
          title={`关联绑定订单 · ${bindingTicket.ticket_no}`}
          onClose={() => setBindingTicket(null)}
          maxWidth="max-w-md"
        >
          <div className="space-y-3 text-xs">
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">同站点订单</span>
              <select
                value={bindOrderId}
                onChange={(e) => setBindOrderId(e.target.value)}
                className={`${erpSelectClass} w-full`}
              >
                {orders
                  .filter((o) => o.store_id === bindingTicket.store_id)
                  .map((o) => (
                    <option key={o.id} value={o.id}>
                      {o.order_no} ({fmtMoney(o.total_amount, o.currency)})
                    </option>
                  ))}
              </select>
            </label>
            </div>
        </AccessibleModal>
      )}
    </div>
  );
}
