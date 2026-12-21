import { useEffect, useRef, useState } from "react";
import { ArrowRight, ChevronDown, LoaderCircle } from "lucide-react";
import { apiFetch, type CopilotRecordList, type CopilotRecord, type HandoffTodoItem, type NavModuleKey, type UserProfile } from "@/lib/api";
import { useWorkspace } from "@/components/ui/WorkspaceContext";
import { MODULE_LABELS } from "@/components/system/HandoffDrawer";
import "./copilot-answers.css";

function linkBlockReason(user: UserProfile | null, module: NavModuleKey) {
  if (!user?.allowed_modules || !Object.hasOwn(MODULE_LABELS, module)) return "暂时无法跳转";
  return user.allowed_modules.includes(module) ? null : "无页面权限";
}

const pages: Partial<Record<NavModuleKey, Record<string, string>>> = {
  inventory: { balances: "分仓库存", age: "批次与库龄", transfers: "调拨与发仓", stocktakes: "盘点差异", txns: "库存流水" },
  sales: { orders: "销售订单" },
  procurement: { orders: "采购订单", restock: "补货工作台" },
  catalog: { master: "商品主档", listings: "多站点 Listing", quotes: "供应商报价", archive: "归档与日志", media: "素材中心", reviews: "竞品快照" },
  rma: { returns: "退货单管理", refunds: "退款审批", reviews: "商品评论" },
  ads: { campaigns: "广告活动", keywords: "搜索词", dayparting: "分时调价", rules: "自动化规则", offsite: "站外引流", billing: "广告对账" },
  finance: { orders: "订单利润", payments: "请款池", settlements: "平台结算", ledger: "资金流水", profit: "利润看板", fx: "汇率版本", invoices: "商业发票" },
  ai_workbench: { runner: "人工测试中心" },
  dashboard: { targets: "目标管理" },
  system: { roles: "角色权限", scope: "店铺授权", audit: "审计日志" },
  logistics: { tracking: "轨迹跟踪" },
};

function destination(row: CopilotRecord) {
  if (row.tab && pages[row.module]?.[row.tab]) return pages[row.module]?.[row.tab];
  if (row.module === "dashboard" && row.ref_id.startsWith("EX-")) return "目标管理与达成预测";
  if (row.module === "ai_workbench" && row.ref_id.startsWith("COORD-")) return "跨部门协同";
  if (row.module === "rma" && row.ref_id.startsWith("TKT-")) return "客服工单";
  if (row.module === "system" && row.tab === "users") return "员工账号管理";
  if (row.module === "system" && row.ref_id.startsWith("RBAC-")) return "角色与菜单权限";
  if (row.module === "procurement" && row.tab === "risk") return "采购风险中心";
  if (row.module === "procurement" && row.tab === "drafts") return "草稿与审批";
  if (row.module === "ai_workbench" && row.tab === "approvals") return "人工审批";
  if (row.module === "logistics" && row.tab === "bills") return "运费账单";
  return MODULE_LABELS[row.module];
}

function Emphasis({ text }: { text: string }) {
  return <>{text.split(/([+-]?\d+(?:\.\d+)?\s*(?:件|天|款|条|票|张|组|个仓库|%|USD|GBP|美元|英镑))/g)
    .map((s, i) => i % 2 ? <b key={i}>{s}</b> : s)}</>;
}

type Stock = NonNullable<CopilotRecord["stock"]>;
function riskLabel(stock: Stock) {
  if (stock.local) return "中转库存";
  if (stock.available != null && stock.available <= 0) return "暂无可售";
  if (stock.risk === "stockout_critical") return "断货风险";
  if (stock.risk === "low_coverage") return "关注到货";
  if (stock.risk === "slow_moving_aging") return "关注积压";
  return stock.cover == null ? "待核实" : "正常";
}

function StockTable({ rows, showSku, open }: { rows: CopilotRecord[]; showSku: boolean; open: (row: CopilotRecord) => void }) {
  const { user } = useWorkspace();
  const showAge = rows.some(row => row.stock?.age != null);
  const showStore = new Set(rows.map(row => row.store_id)).size > 1;
  const basis = new Set(rows.flatMap(row => {
    const s = row.stock!;
    return s.local ? [] : [`近 ${s.window} 天销量${s.sales_through ? "截至 " + s.sales_through : "截止日待核实"}`];
  }));
  const amount = (n: number | null) => n == null ? "待核实" : n + " 件";
  return <>
    <div className="cp-stock-scroll">
      <table className="cp-stock" aria-label="分仓库存">
        <thead><tr><th scope="col">{showSku ? "商品 / 仓库" : "仓库"}</th>
          <th scope="col">可用库存</th><th scope="col">在途</th><th scope="col">可售天数</th>
          {showAge && <th scope="col">平均库龄</th>}<th scope="col">状态</th>
        </tr></thead>
        {rows.map(row => {
          const s = row.stock!;
          const blocked = linkBlockReason(user, row.module);
          const risk = s.available != null && s.available <= 0 && !s.local ? "stockout_critical" : s.risk;
          const showOutlook = s.outlook && (!showSku || s.risk !== "normal" || !!s.inbound);
          return <tbody key={[row.store_id, row.ref_id, row.warehouse_code].join("/")} data-risk={risk}>
            <tr onClick={blocked ? undefined : () => open(row)} data-link={!blocked}>
              <th scope="row">
                {showSku && <span>{s.product === row.ref_id ? row.ref_id : s.product + " · " + row.ref_id}</span>}
                <button type="button" disabled={!!blocked} title={blocked ?? "查看分仓库存"}
                  aria-label={`查看 ${row.ref_id} ${row.warehouse_code} 分仓库存`}>
                  {s.warehouse}<ArrowRight size={13} />
                </button>
                <small>{[s.warehouse !== row.warehouse_code && row.warehouse_code, showStore && row.store_id].filter(Boolean).join(" · ")}</small>
                {basis.size > 1 && !s.local && <small>近 {s.window} 天销量截至 {s.sales_through ?? "待核实"}</small>}
              </th>
              <td data-label="可用库存"><strong>{amount(s.available)}</strong></td>
              <td data-label="在途">{amount(s.inbound)}{!!s.inbound && <small>{s.eta ? "预计 " + s.eta + " 到仓" : "到仓时间待定"}</small>}</td>
              <td data-label="可售天数">{s.local ? "不适用" : s.cover == null ? "待核实" : s.cover + " 天"}</td>
              {showAge && <td data-label="平均库龄">{s.age == null ? "待核实" : s.age + " 天"}</td>}
              <td data-label="状态"><span className="cp-risk-label">{riskLabel(s)}</span></td>
            </tr>
            {showOutlook && <tr><td colSpan={showAge ? 6 : 5} className="cp-stock-outlook">{s.outlook}</td></tr>}
          </tbody>;
        })}
      </table>
    </div>
    <p className="cp-stock-basis">业务日 {rows[0].stock!.business_day}
      {basis.size === 1 && <> · {[...basis][0]}</>}
      {!!basis.size && <> · 可售天数按分仓可用量和日均销量估算，不含在途。</>}
    </p>
  </>;
}

export function CopilotRecords({ list }: { list: CopilotRecordList }) {
  const { user, go } = useWorkspace();
  const [all, setAll] = useState(false);
  const request = useRef<AbortController | null>(null);
  const [busy, setBusy] = useState<number | null>(null);
  const [error, setError] = useState("");
  useEffect(() => () => request.current?.abort(), []);

  async function open(row: CopilotRecord, index: number) {
    if (linkBlockReason(user, row.module) || request.current) return;
    setError("");
    if (row.todo_id) {
      // A saved conversation can outlive the assignment. Reading this endpoint never marks it read.
      const controller = new AbortController();
      request.current = controller;
      setBusy(index);
      try {
        const data = await apiFetch<{ items: HandoffTodoItem[] }>("/api/system/todos", { signal: controller.signal });
        if (controller.signal.aborted) return;
        const current = data.items.find(t => t.id === row.todo_id);
        if (!current || current.status !== "open" || current.target_module !== row.module ||
            current.target_tab !== row.tab || current.ref_id !== row.ref_id) {
          setError("这条待办已办结、已变更或不再可见，请重新查询待办。");
          return;
        }
      } catch {
        if (!controller.signal.aborted) setError("暂时无法核对待办状态，请稍后重试。");
        return;
      } finally {
        request.current = null;
        if (!controller.signal.aborted) setBusy(null);
      }
    }
    const { store_id, warehouse_code, currency } = row;
    go(row.module, row.tab, row.ref_id, { store_id, warehouse_code, currency });
  }

  const priority = (row: CopilotRecord) => row.stock?.risk === "stockout_critical" ? 0
    : row.stock?.risk === "low_coverage" ? 1 : row.stock?.local ? 3 : 2;
  const stock = list.items.filter(row => row.stock).sort((a, b) => priority(a) - priority(b));
  const others = list.items.filter(row => !row.stock);
  const first = stock[0];
  const single = first && stock.every(row => row.ref_id === first.ref_id);
  const [lead, ...context] = list.heading.split("\n");
  const limit = 5;
  const preview = (rows: CopilotRecord[]) => all ? rows : rows.slice(0, limit);
  const remaining = Math.max(0, stock.length - limit) + Math.max(0, others.length - limit);
  return <div className="cp-records">
    {single && <div className="cp-subject">{first.stock!.product}
      {first.stock!.product !== first.ref_id && <span>{first.ref_id}</span>}</div>}
    <div className="cp-record-heading"><strong><Emphasis text={lead} /></strong></div>
    {context.map((line, i) => <p className="cp-record-context" key={i}><Emphasis text={line} /></p>)}
    {!!stock.length && <StockTable rows={preview(stock)} showSku={!single} open={row => void open(row, list.items.indexOf(row))} />}
    <ol>
      {preview(others).map((row, index) => {
        const blocked = linkBlockReason(user, row.module);
        return <li key={row.todo_id ?? row.module + row.ref_id + index}>
          <button type="button" disabled={!!blocked || busy !== null} onClick={() => void open(row, index)}>
            <span className="cp-record-index">{index + 1}</span>
            <span className="cp-record-copy">
              <strong>{row.title}</strong>
              {row.is_read != null && <span className="cp-read" data-unread={!row.is_read}>{row.is_read ? "已读" : "未读"}</span>}
              {row.detail && <span className="cp-record-detail">{row.detail}</span>}
            </span>
            <span className="cp-record-link">
              {blocked ?? (busy === index ? <>核对中 <LoaderCircle size={14} className="animate-spin" /></>
                : <>{destination(row)} <ArrowRight size={15} /></>)}
            </span>
          </button>
        </li>;
      })}
    </ol>
    {remaining > 0 && <button type="button" className="cp-more" aria-expanded={all} onClick={() => setAll(!all)}>
      {all ? "收起明细" : `再看 ${remaining} 条明细`}<ChevronDown size={14} />
    </button>}
    {list.notes.map((note, i) => <p key={i}>{note}</p>)}
    {error && <p role="alert">{error}</p>}
  </div>;
}
