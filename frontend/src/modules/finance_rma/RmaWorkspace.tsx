import { Inbox, ShieldAlert, Package, MessageSquareText } from "lucide-react";
import { Head, ChartCard, Plot, Ring } from "@/components/ui/Workspace";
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
  runAIScenario,
  type AIScenarioResponse,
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
  PillSwitch,
  SubTabs,
  erpInputClass,
  erpSelectClass,
} from "@/components/ui/primitives";
import { AIPanel } from "@/components/ai/AIPanel";

type RmaTab = "messages" | "feedback" | "templates" | "returns" | "refunds" | "tickets" | "reviews";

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
  const canWarehouseQc = !profile || ["admin", "warehouse"].includes(profile.role);

  const [tab, setTab] = useState<RmaTab>(profile?.role==="finance"?"refunds":"tickets");
  const [overview, setOverview] = useState<any | null>(null);
  const [returns, setReturns] = useState<any[]>([]);
  const [refunds, setRefunds] = useState<any[]>([]);
  const [tickets, setTickets] = useState<any[]>([]);
  const [reviews, setReviews] = useState<any[]>([]);
  const [orders, setOrders] = useState<any[]>([]);

  const [aiResult, setAiResult] = useState<AIScenarioResponse | null>(null);
  const [loadingAi, setLoadingAi] = useState(false);
  const [loading, setLoading] = useState(false);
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
  const [refundModalOpen, setRefundModalOpen] = useState(false);
  const [rfOrderId, setRfOrderId] = useState("");
  const [rfSummary, setRfSummary] = useState<any | null>(null);
  const [rfType, setRfType] = useState<"return_refund" | "refund_only_exception">("refund_only_exception");
  const [rfReturnId, setRfReturnId] = useState("");
  const [rfSkuId, setRfSkuId] = useState("");
  const [rfAmount, setRfAmount] = useState("");
  const [rfReason, setRfReason] = useState("");
  const [rfRequestKey, setRfRequestKey] = useState("");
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
        apiFetch<{ items: any[] }>("/api/finance-rma/returns"),
        apiFetch<{ items: any[] }>("/api/finance-rma/refunds"),
        apiFetch<{ items: any[] }>("/api/finance-rma/tickets"),
        apiFetch<{ items: any[] }>("/api/finance-rma/reviews"),
        canSales
          ? apiFetch<{ items: any[] }>("/api/sales-ads/orders?limit=40").catch(() => ({ items: [] }))
          : Promise.resolve({ items: [] }),
      ]);
      setOverview(ovRes);
      setReturns(retRes.items || []);
      setRefunds(refRes.items || []);
      setTickets(tktRes.items || []);
      setReviews(revRes.items || []);
      const fallbackOrders = Array.from(
        new Map(
          (retRes.items || []).map((r: any) => [
            r.order_id,
            { id: r.order_id, order_no: r.order_id, store_code: r.store_id, store_id: r.store_id, status: "shipped", total_amount: 29.99, currency: r.store_id === "store-amz-uk" ? "GBP" : "USD" },
          ]),
        ).values(),
      );
      setOrders(ordRes.items?.length ? ordRes.items : fallbackOrders);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [canSales]);

  useEffect(() => {
    setAiResult(null);
    void loadAll();
  }, [loadAll, userVersion]);

  useEffect(() => {
    if (!deepLink || deepLink.module !== "rma") return;
    if (deepLink.refId?.startsWith("TKT-")) setTab("tickets");
    else if (deepLink.refId?.startsWith("RF-") || deepLink.refId?.startsWith("rf-")) setTab("refunds");
    else if (deepLink.refId?.startsWith("RMA-")) setTab("returns");
  }, [deepLink]);

  async function loadOrderRefundable(orderId: string, forReturn = false) {
    if (!orderId) return;
    try {
      const sum = await apiFetch<any>(`/api/finance-rma/orders/${orderId}/refundable-summary`);
      if (forReturn) {
        setRetSummary(sum);
        if (sum.items?.[0]) {
          setRetForm((prev) => ({ ...prev, order_id: orderId, sku_id: sum.items[0].sku_id }));
        }
      } else {
        setRfSummary(sum);
        setRfOrderId(orderId);
        setRfSkuId(sum.items?.[0]?.sku_id || "");
        const matchedRet = returns.find((r) => r.order_id === orderId && r.status === "received");
        setRfReturnId(matchedRet?.id || "");
        setRfAmount(String(Number(sum.remaining_refundable || 0).toFixed(2)));
        setRfReason("");
        setRfFieldErr(null);
        setRfRequestKey(`rf-${sum.order_no}-${Date.now().toString().slice(-5)}`);
      }
    } catch (e) {
      setRfFieldErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function runRmaAgent() {
    setLoadingAi(true);
    setErr(null);
    try {
      setAiResult(await runAIScenario("return_insights"));
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setLoadingAi(false);
    }
  }

  async function handleCreateReturn() {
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
      setErr(e instanceof Error ? e.message : String(e));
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

  async function handleQuickWarehouseQc(ret: any) {
    setErr(null);
    setNotice(null);
    try {
      const rem = Math.max(1, ret.requested_qty - ret.received_qty);
      await apiFetch(`/api/finance-rma/returns/${ret.id}/qc-receive`, {
        method: "POST",
        body: JSON.stringify({
          sellable_qty: rem,
          damaged_qty: 0,
          request_key: `rma-finqc-${ret.return_no}-${Date.now().toString().slice(-5)}`,
        }),
      });
      setNotice(`退货单 ${ret.return_no} 已完成质检收货入库，并交接财务复核退款`);
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function handleSubmitRefund() {
    if (!rfSummary || rfSubmitting) return;
    const amt = Number(rfAmount);
    const remaining = Number(rfSummary.remaining_refundable || 0);
    if (!Number.isFinite(amt) || amt <= 0) {
      setRfFieldErr("请输入大于 0 的有效退款金额");
      return;
    }
    if (amt > remaining + 1e-6) {
      setRfFieldErr(
        `超出可退余额 ${rfSummary.currency} ${(amt - remaining).toFixed(2)}，最多可退 ${rfSummary.currency} ${remaining.toFixed(2)}`,
      );
      return;
    }
    if (rfType === "refund_only_exception" && !rfReason.trim()) {
      setRfFieldErr("例外仅退款必须填写凭证与原因");
      return;
    }
    setRfSubmitting(true);
    setRfFieldErr(null);
    try {
      const res = await apiFetch<any>("/api/finance-rma/refunds", {
        method: "POST",
        body: JSON.stringify({
          order_id: rfOrderId,
          sku_id: rfSkuId,
          refund_type: rfType,
          return_id: rfType === "return_refund" ? rfReturnId || null : null,
          amount: amt,
          currency: rfSummary.currency,
          reason: rfReason,
          request_key: rfRequestKey.trim(),
        }),
      });
      setRefundModalOpen(false);
      setNotice(`退款审批单 ${res.refund_no} 已提交（在审占额已实时锁定，防止并发超额退款）`);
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

  const shippedOrders = orders.filter((o) => ["paid", "partially_shipped", "shipped"].includes(o.status));
  const openTicketsCount = tickets.filter((t) => t.status !== "resolved").length;

  // Live over-refund validation per DESIGN.md
  const typedAmt = Number(rfAmount);
  const remainingAmt = Number(rfSummary?.remaining_refundable ?? 0);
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
    if(canOps)apiFetch<{items:any[]}>("/api/catalog/stores").then(d=>setStores(d.items)).catch(e=>setErr(e.message));
  },[canOps]);
  const feedback=tickets.filter(t=>t.ticket_no.startsWith("TKT-FB-"));
  const ticketsShown=(tab==="feedback"?feedback:tickets).filter(t=>!queue||t.status===queue);
  const active=ticketsShown.find(t=>t.id===selected)||ticketsShown[0];
  useEffect(()=>{setDraft(active?.ai_reply_draft||"")},[active?.id,active?.ai_reply_draft]);
  useEffect(()=>{
    if(deepLink?.refId)select(tickets.find(t=>t.ticket_no===deepLink.refId)?.id||"");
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
  return (
    <div className="v214 rma" aria-busy={loading}>
      <Head title="售后与客服中心">
        <button className="bi-primary" onClick={()=>void runRmaAgent()} disabled={loadingAi}>✦ Agent 09 售后洞察</button>
        {canOps&&<button disabled={loading} onClick={()=>{setMail({kind:"mail",store_id:stores[0]?.id||"",subject:"",customer_message:""});setInbox(true)}}>＋ 模拟接收买家来信</button>}
        {canApply&&(
              <Button
                size="sm"
                variant="outline"
                onClick={() => {
                  const defaultOrd = shippedOrders[0];
                  setRefundModalOpen(true);
                  if (defaultOrd) void loadOrderRefundable(defaultOrd.id, false);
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
      {inbox && <AccessibleModal title="模拟接收买家来信" onClose={()=>setInbox(false)}>
        <div className="grid gap-3">
          <select aria-label="店铺" value={mail.store_id} onChange={e=>setMail({...mail,store_id:e.target.value})}>{stores.map(x=><option value={x.id} key={x.id}>{x.store_code}</option>)}</select>
          <select aria-label="来信类型" value={mail.kind} onChange={e=>setMail({...mail,kind:e.target.value})}><option value="mail">客服邮件</option><option value="feedback">Feedback</option></select>
          <input placeholder="主题" maxLength={200} value={mail.subject} onChange={e=>setMail({...mail,subject:e.target.value})}/>
          <textarea placeholder="买家留言" maxLength={3000} value={mail.customer_message} onChange={e=>setMail({...mail,customer_message:e.target.value})}/>
          {err&&<p role="alert">{err}</p>}
          <Button disabled={saving||!mail.subject.trim()||!mail.customer_message.trim()||!mail.store_id} onClick={()=>void saveMessage(false)}>接收来信</Button>
        </div>
      </AccessibleModal>}
      {(aiResult || loadingAi) && (
        <AIPanel title="Agent 09 · 售后退货高频原因聚类与改进建议" result={aiResult} loading={loadingAi} error={null} />
      )}

      <SubTabs active={tab==="refunds"?"returns":tab} onChange={key=>{setQueue("");setTab(key)}} ariaLabel="售后与客服中心子页签"
        tabs={[{key:"tickets",label:"客服工单与邮件"},{key:"messages",label:"多语言消息中心"},{key:"returns",label:"RMA退货与仅退款"},{key:"reviews",label:"商品评论分析"},{key:"feedback",label:"Feedback管理"},{key:"templates",label:"邮件模板与统计"}]}/>
      {tab==="tickets"&&<div className="vzPair" style={{marginBottom:18}}>
        <ChartCard title="退货与客诉原因" sub={"授权范围 · "+reasonTotal+" 条记录 · 每张单据按主因计一次"}>
          <Plot kind="bar" unit="%" labels={["记录占比"]} rows={reasons.map(([k,n],i)=>({name:REASON_LABELS[k]?.split(" (")[0].replace("买家无理由退回","改变主意")||k,v:[n*100/reasonTotal],color:[0,1,3,2,4][i%5],hint:(REASON_LABELS[k]||k)+" · "+n+" 条"}))}/>
          <details className="vzDetail"><summary>查看原因明细</summary>{reasons.map(([k,v])=><p key={k}>{REASON_LABELS[k]||k} · {v} 条</p>)}</details>
        </ChartCard>
        <ChartCard title="工单与 RMA 状态" sub="授权范围 · 按当前状态计数">
          <Ring items={statusSlices} center={String(statusSlices.reduce((n,x)=>n+x.value,0))} caption="条记录"/>
        </ChartCard>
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
                  if (firstOrd) void loadOrderRefundable(firstOrd.id, true);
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
            <table className="w-full min-w-[820px] text-left text-xs">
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
                      <CopyCode text={r.return_no} />
                    </td>
                    <td className="px-4 py-3 font-mono">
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
                        {r.status === "authorized" &&
                          (canWarehouseQc ? (
                            <Button size="sm" onClick={() => void handleQuickWarehouseQc(r)}>
                              质检入库
                            </Button>
                          ) : (
                            <Badge tone="slate">待仓库质检</Badge>
                          ))}
                        {r.status === "received" && canApply && (
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => {
                              setRefundModalOpen(true);
                              setRfType("return_refund");
                              void loadOrderRefundable(r.order_id, false).then(() => setRfReturnId(r.id));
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
            </table>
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
            <table className="w-full min-w-[780px] text-left text-xs">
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
                      <CopyCode text={rf.refund_no} />
                      <div className="mt-0.5 text-[11px] text-[#64748B]">{rf.refund_type}</div>
                    </td>
                    <td className="px-4 py-3 font-mono">
                      {rf.order_id} · <span className="font-semibold text-indigo-700">{rf.sku_code}</span>
                    </td>
                    <td className="px-4 py-3 text-right font-bold text-rose-600 tabular-nums">
                      {fmtMoney(rf.amount, rf.currency)}
                    </td>
                    <td className="px-4 py-3 text-[#64748B]">{rf.reason || "退货质检后退款"}</td>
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
                        {rf.status === "requested" && canDecideRefund && (
                          <>
                            <Button size="sm" onClick={() => void handleRefundDecision(rf.id, true)}>
                              <ShieldCheck className="h-3.5 w-3.5" />
                              批准
                            </Button>
                            <Button size="sm" variant="outline" onClick={() => void handleRefundDecision(rf.id, false)}>
                              驳回
                            </Button>
                          </>
                        )}
                        {rf.status === "approved" && canRefund && (
                          <Button size="sm" onClick={() => void handleConfirmRefund(rf.id)}>
                            确认模拟退款
                          </Button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </CardContent>
        </Card>
      )}

      {["tickets","feedback","messages"].includes(tab)&&<div className="grid gap-3 lg:grid-cols-[232px_minmax(0,1fr)]">
        <Card>
          <CardHeader className="flex flex-wrap items-center justify-between gap-1">工单队列
            <select value={queue} aria-label="工单状态" onChange={e=>setQueue(e.target.value)}>
              <option value="">全部工单 ({tickets.length})</option>
              {["open","evidence_pending","resolved"].map(k=><option key={k} value={k}>{names[k]}</option>)}
            </select>
          </CardHeader>
          {ticketsShown.map(t=><button key={t.id} onClick={()=>select(t.id)} aria-pressed={active?.id===t.id} className="mb-2 grid w-full gap-1 rounded-xl border border-slate-100 p-3 text-left text-xs aria-pressed:border-indigo-400">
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
      {tab==="templates"&&<Card>
        <CardHeader>邮件模板与统计 · 已办结 {tickets.length-openTicketsCount} / {tickets.length}</CardHeader>
        {Object.entries(templates).map(([lang,lines])=><div key={lang} className="border-t border-slate-200 py-3"><b>{lang}</b>
          {lines.map(t=><p className="my-2" key={t}>{t}　<button className="v-link" onClick={()=>{setDraft(t);setLanguage(lang);setTab("messages")}}>使用模板</button></p>)}
        </div>)}
      </Card>}
      {tab === "reviews" && (
        <Card>
          <CardHeader>
            <span className="text-sm font-semibold text-[#171826]">授权站点商品评价监控</span>
          </CardHeader>
          <CardContent className="space-y-2.5 text-xs">
            {reviews.map((r) => (
              <div key={r.id} className="rounded-xl border border-slate-200 p-3.5">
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
      {refundModalOpen && (
        <AccessibleModal
          title="申请退款 / 仅退款（实时核算剩余可退额度）"
          subtitle="提交前自动扣减已退金额与在审占额；切换订单自动重算并清除上一单凭证"
          onClose={() => setRefundModalOpen(false)}
          maxWidth="max-w-lg"
        >
          <div className="space-y-4 text-xs">
            <label className="block space-y-1">
              <span className="font-semibold text-slate-700">1. 选择原销售订单 *</span>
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
              </select>
            </label>

            {rfSummary && (
              <div className="rounded-xl border border-indigo-200/90 bg-indigo-50/40 p-4">
                <div className="flex items-baseline justify-between gap-2">
                  <span className="font-semibold text-[#4A4D63]">当前剩余最多可退金额</span>
                  <span className="text-2xl font-bold text-[#171826] tabular-nums">
                    {rfSummary.currency} {Number(rfSummary.remaining_refundable).toFixed(2)}
                  </span>
                </div>
                <div className="mt-2 flex flex-wrap items-center gap-3 border-t border-indigo-100 pt-2 text-[11px] tabular-nums text-[#64748B]">
                  <span>原单实收：{rfSummary.currency} {Number(rfSummary.paid_amount).toFixed(2)}</span>
                  <span>·</span>
                  <span>已退入账：{rfSummary.currency} {Number(rfSummary.refunded_amount).toFixed(2)}</span>
                  <span>·</span>
                  <span className="font-medium text-amber-800">
                    在审占额：{rfSummary.currency} {Number(rfSummary.pending_hold_amount).toFixed(2)}
                  </span>
                </div>
              </div>
            )}

            <div className="space-y-1.5">
              <span className="font-semibold text-slate-700">2. 退款路径政策</span>
              <PillSwitch
                value={rfType}
                onChange={setRfType}
                options={[
                  { key: "refund_only_exception", label: "仅退款（例外路径 · 须填原因）" },
                  { key: "return_refund", label: "普通退货退款（须关联已收货RMA）" },
                ]}
              />
            </div>

            {rfType === "return_refund" && (
              <label className="block space-y-1">
                <span className="font-semibold text-slate-700">关联已质检入库退货单 *</span>
                <select
                  value={rfReturnId}
                  onChange={(e) => setRfReturnId(e.target.value)}
                  className={`${erpSelectClass} w-full`}
                >
                  <option value="">请选择已收货退货单</option>
                  {returns
                    .filter((r) => r.order_id === rfOrderId && r.status === "received")
                    .map((r) => (
                      <option key={r.id} value={r.id}>
                        {r.return_no}（已收 {r.received_qty} 件）
                      </option>
                    ))}
                </select>
              </label>
            )}

            <div className="grid grid-cols-2 gap-3">
              <label className="space-y-1">
                <span className="font-semibold text-slate-700">
                  3. 申请退款金额 ({rfSummary?.currency || "USD"}) *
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
              </label>
              <label className="space-y-1">
                <span className="font-semibold text-slate-700">幂等键 request_key *</span>
                <input
                  value={rfRequestKey}
                  onChange={(e) => setRfRequestKey(e.target.value)}
                  className={`${erpInputClass} font-mono`}
                />
              </label>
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
              <span className="font-semibold text-slate-700">4. 凭证与申请理由 {rfType === "refund_only_exception" ? "*" : ""}</span>
              <textarea
                rows={2}
                value={rfReason}
                onChange={(e) => setRfReason(e.target.value)}
                placeholder="记录客诉证据编号或补偿协商说明..."
                className="w-full rounded-lg border border-slate-300 p-2.5 text-xs outline-none focus:border-indigo-500"
              />
            </label>

            <div className="flex justify-end gap-2 pt-2">
              <Button variant="outline" onClick={() => setRefundModalOpen(false)}>
                取消
              </Button>
              <Button disabled={rfSubmitting || overDiff > 1e-6} onClick={() => void handleSubmitRefund()}>
                {rfSubmitting ? "提交中…" : "提交审批"}
              </Button>
            </div>
          </div>
        </AccessibleModal>
      )}

      {/* New Return Modal */}
      {newReturnOpen && (
        <AccessibleModal title="发起买家退货申请 (RMA)" onClose={() => setNewReturnOpen(false)} maxWidth="max-w-md">
          <div className="space-y-3 text-xs">
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">已发货订单 *</span>
              <select
                value={retForm.order_id}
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
            {retSummary?.items?.[0] && (
              <div className="rounded-lg bg-slate-50 p-2.5 text-[#64748B] tabular-nums">
                商品 <b className="font-mono text-indigo-700">{retSummary.items[0].sku_code}</b> · 已发{" "}
                {retSummary.items[0].shipped_qty} 件 · 当前剩余可退件数：<b>{retSummary.items[0].returnable_qty} 件</b>
              </div>
            )}
            <div className="grid grid-cols-2 gap-2">
              <label className="space-y-1">
                <span className="font-medium text-slate-700">退货数量 *</span>
                <input
                  type="number"
                  min="1"
                  value={retForm.requested_qty}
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
            <div className="flex justify-end gap-2 pt-2">
              <Button variant="outline" onClick={() => setNewReturnOpen(false)}>
                取消
              </Button>
              <Button onClick={() => void handleCreateReturn()}>提交退货申请</Button>
            </div>
          </div>
        </AccessibleModal>
      )}

      {/* Bind Ticket Modal */}
      {bindingTicket && (
        <AccessibleModal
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
            <div className="flex justify-end gap-2 pt-2">
              <Button variant="outline" onClick={() => setBindingTicket(null)}>
                取消
              </Button>
              <Button onClick={() => void handleBindTicketOrder()}>确认绑定</Button>
            </div>
          </div>
        </AccessibleModal>
      )}
    </div>
  );
}
