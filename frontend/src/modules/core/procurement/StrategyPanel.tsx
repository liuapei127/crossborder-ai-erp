import { useState, type FormEvent } from "react";
import { Button } from "@/components/ui/primitives";
import type { ReplenishmentStrategy, StrategyOptions } from "@/lib/api";
import { inputClass, money } from "./ui";
import { CostCharts } from "./ReplenishmentCharts";

function Assumptions({ data, transit, disabled, checking, onApply }: Props) {
  const o = data.options;
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    const optional = (key: string) => values.get(key) ? Number(values.get(key)) : undefined;
    onApply({currency: data.currency, promo_pct: Number(values.get("promo_pct")),
      promo_start: optional("promo_start"), seasonal_pct:optional("seasonal_pct"), lost_pct:optional("lost_pct"),
      adaptive:values.has("adaptive"), lead_deviation:optional("lead_deviation"), budget:optional("budget"),
      promo_days: Number(values.get("promo_days")), annual_pct: Number(values.get("annual_pct")),
      rate_id: optional("standard_rate") == null ? o.rate_id : undefined, standard_rate: optional("standard_rate"), unit_loss: optional("unit_loss"),
      fast_days: optional("fast_days"), fast_rate: optional("fast_rate")});
  }
  function field(name: keyof StrategyOptions, label: string, max: number, placeholder?: string,
                 min = 0, step: number | "any" = 1) {
    return <label className="min-w-0">{label}
      <input name={name} type="number" className={inputClass + " mt-1"} min={min} max={max} step={step}
        required={placeholder === undefined} defaultValue={String(o[name] ?? "")} placeholder={placeholder}/>
    </label>;
  }
  return <details>
    <summary className="cursor-pointer font-medium text-indigo-700">调整促销、运费与持有成本</summary>
    <form className="mt-3 space-y-3" onSubmit={submit}>
      {o.rate_id && <Button variant="outline" size="sm" type="button" disabled={disabled}
        onClick={() => onApply({...o, rate_id:undefined})}>移除实时报价并重新比较</Button>}
      <p>{data.rate_source}。单件金额统一为 {data.currency}。留空沿用可用的历史报价及售价减进价估值。</p>
      <fieldset disabled={disabled} className="grid min-w-0 grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-4">
        {field("promo_pct", "促销销量变化 (%)", 300, undefined, -90)}
        {field("promo_start", "活动从第几天开始", 365, undefined, 1)}
        {field("promo_days", "活动持续天数", 180, undefined, 1)}
        {field("seasonal_pct", "季节销量变化 (%)", 200, undefined, -80)}
        {field("lost_pct", "断货漏失需求补回 (%)", 100)}
        {field("budget", "单方案货款上限", 1000000000, "不限", 0, 0.01)}
        {field("lead_deviation", "交期标准差（天）", 60, undefined, 0, "any")}
        <label className="flex items-center gap-2"><input type="checkbox" name="adaptive" defaultChecked={o.adaptive}/>动态安全库存</label>
        {field("annual_pct", "年持有费率 (%)", 100, undefined, 0, "any")}
        {field("unit_loss", "每少卖一件的损失", 1000000, data.unit_loss?.toFixed(2) ?? "请填写", 0, "any")}
        {field("standard_rate", "常规单件运费", 1000000, data.standard_rate?.toFixed(2) ?? "请填写", 0, "any")}
        {transit > 0 && <>
          {field("fast_days", "加急头程天数", transit - 1, "选填")}
          {field("fast_rate", "加急单件运费", 1000000, "选填", 0, "any")}
        </>}
      </fieldset>
      <p>季节和漏失比例为人工假设，按乘法调整。动态安全库存按销量波动和交期标准差估算，目标周期服务水平约 95%。货款上限只约束本次成本方案，不影响覆盖公式。</p>
      <div className="flex flex-wrap items-center gap-3">
        <Button size="sm" variant="outline" type="submit" disabled={disabled}>{checking ? "核查中…" : "重新比较方案"}</Button>
        <span className="text-slate-500">加急天数和运费需同时填写。试算不会改变拟单基准。</span>
      </div>
    </form>
  </details>;
}

type Props = {data: ReplenishmentStrategy; transit: number; disabled: boolean; checking: boolean;
  onChoose?: (id: string) => void; onApply: (options: StrategyOptions) => void};

export function StrategyPanel(props: Props) {
  const {data: d} = props;
  const [selected, select] = useState(d.best ?? 0);
  const best = d.best == null ? null : d.cases[d.best];
  const row = d.cases[selected];
  const match = (c: typeof row) => d.offers?.find(o => o.base_match)?.cases.find(q =>
    q.route === c.route && q.qty === c.qty && q.delay === c.delay);
  const adopt = (c: typeof row, label: string) => {
    const quote = match(c);
    return quote?.cost_complete && quote.comparison != null && props.onChoose && <Button type="button" size="sm" variant="outline"
      disabled={props.disabled} onClick={() => props.onChoose?.(quote.choice_id)}>{label} · {c.qty} 件</Button>;
  };
  const price = (n: number | null) => n == null ? "待核价" : money(n, d.currency);
  const decimal = (n: number | null) => n == null ? "待核价" : n.toFixed(2);
  const transfers = d.routes[row?.route ?? "常规"] ?? [];
  const warehouse = (id: string) => d.destinations.find(w => w.warehouse_id === id)?.warehouse ?? id;
  return <section aria-label="销量预测与采购成本" className="min-w-0 space-y-3 border-b border-slate-100 pb-4 text-xs leading-5 text-slate-700">
    <div className="flex flex-wrap items-baseline justify-between gap-x-2">
      <h3 className="text-sm font-semibold text-slate-900">销量预测与采购成本</h3>
      <span className="text-slate-500">未来 {d.horizon} 天 · {d.demand == null ? "需求待核" : `预测需求 ${d.demand} 件`}</span>
    </div>
    <details className="rp-more" aria-label="成本核对" open={!d.cost_complete}>
      <summary>{d.cost_complete ? "成本核对 · 项目齐全" : "成本待补齐 · 暂不能采用成本方案"} · {d.live_enabled ? "可询价" : "非实时运价"}</summary>

      <ul className="grid gap-x-4 sm:grid-cols-2">
        {d.cost_checks?.map(c => <li key={c.name} className={c.ok ? "" : "font-medium text-amber-900"}>
          {c.ok ? "✓" : "待补"} {c.name} · {c.source}
        </li>)}
      </ul>
      <p className="text-slate-500">{d.live_enabled ? "已配置询价服务，可按单店单仓询价。EasyPost 需商品外箱尺寸、毛重、装箱数和仓库地址，按整箱估算。" : "尚未接入实时物流报价。"}补录报价或调整运费后请重新比较，审批时会复核所选版本。</p>
    </details>
    {d.options.adaptive && <p className="font-medium">动态安全库存 {d.destinations.reduce((n,w) => n + (w.safety ?? 0), 0)} 件 · 交期标准差 {d.options.lead_deviation} 天</p>}
    {d.options.budget != null && <p>本次成本方案货款上限 {price(d.options.budget)}</p>}
    {best && <div className="space-y-1 rounded-lg bg-emerald-50 px-3 py-2 text-emerald-950">
      <div className="font-semibold">{best.qty ? `成本优选 · ${d.order_date} 采购 ${best.qty} 件 · ${best.route}头程 ${best.transit} 天` : "成本优选 · 暂不增购"}</div>
      <p>按决策基准日推演，转运 {best.transfer} 件，预计少卖 {best.lost} 件，期末余 {best.ending} 件。
        {d.saving != null && d.saving > 0 && <>相比基准日按覆盖公式采购，预计节省 {price(d.saving)}。</>}
        选择后还需确认拟单。</p>
      {adopt(best, "采用成本优选")}
    </div>}
    {!!d.issues.length && <p className="border-l-2 border-amber-500 pl-3 text-amber-900">暂不推荐采购方案。{d.issues.join("。")}</p>}
    <CostCharts data={d} selected={selected} onSelect={select}/>
    <details>
      <summary className="cursor-pointer font-medium text-indigo-700">预测依据与分仓明细 · {d.forecasts.length} 家店铺 / {d.destinations.length} 个仓</summary>
      {d.forecasts.map(f => <div key={f.store_id} className="mt-2 border-b border-slate-100 pb-2">
        <strong>{f.store} · {f.market}</strong>
        <p>观察 {f.observed} 天，缺采 {f.missing ?? 0} 天，含待核 {f.pending} 件。{f.reason}</p>
        {f.qty != null && <>
          <p>{f.method} · {f.trend_pct != null ? `周环比 ${f.trend_pct}% · ` : ""}
            {f.weekday ? "已校正星期差异" : "样本不足以估计周内规律"} · 基础日均 {f.base_daily} 件。</p>
          <p>前 {Math.min(7,d.horizon)} 天预计 {f.next_week} 件，全期 {f.qty} 件。
            {f.mae == null ? "暂无足够回测样本。" : `留出最近一周回测，日均绝对误差 ${f.mae} 件。`}</p>
          {f.routes.map(r => <div key={r.warehouse}>分配至 {r.warehouse} · {r.qty} 件</div>)}
        </>}
      </div>)}
      {d.destinations.map(w => {
        const detail = row?.details.find(item => item.warehouse_id === w.warehouse_id);
        return <div className="mt-2" key={w.warehouse_id}><strong>{w.warehouse}</strong>
          <p>可用 {w.available} 件 · 已计入到货 {w.confirmed} 件 · 预测需求 {w.demand ?? "待核"} · 安全库存 {w.safety ?? "待核"}</p>
          {detail && <p>所选方案新增采购 {detail.purchase} 件，预计少卖 {detail.lost} 件，期末余 {detail.ending} 件。</p>}
        </div>;
      })}
      <p className="mt-2 font-medium">国内可调供给共 {d.domestic} 件，含符合条件的未收采购单</p>
      {transfers.map((m,i) => <p key={i} className="break-words">{m.source} · {m.ref} → {warehouse(m.target)} · {m.qty} 件 · 第 {m.day} 天预计可售</p>)}
    </details>
    {row && <details>
      <summary className="cursor-pointer font-medium text-indigo-700">比较 {d.cases.length} 个方案 · 查看成本明细</summary>
      <p className="mt-2 text-slate-500">选择方案查看分仓及金额。下单时间相对决策基准日，金额以 {d.currency} 计。</p>
      <div className="mt-2 grid grid-cols-[minmax(0,1fr)_42px_42px_68px] px-1 text-right text-slate-500 sm:grid-cols-[minmax(0,1fr)_80px_80px_96px]">
        <span className="text-left">方案 / 下单时间</span><span>增购</span><span>少卖</span><span>对比成本</span>
      </div>
      {d.cases.map((c,i) => <button type="button" key={i} aria-pressed={selected === i} onClick={() => select(i)}
        className="grid w-full cursor-pointer grid-cols-[minmax(0,1fr)_42px_42px_68px] items-center rounded px-1 py-1.5 text-right tabular-nums hover:bg-slate-50 aria-pressed:bg-indigo-50 aria-pressed:text-indigo-900 sm:grid-cols-[minmax(0,1fr)_80px_80px_96px]">
        <span className="text-left">{i === d.best && <strong className="mr-1 text-emerald-800">优选</strong>}
          {c.route} · {c.label}{c.delay == null ? "" : c.delay ? ` · ${c.delay} 天后` : " · 基准日"}
          {c.buffer_gap > 0 && <span className="block text-amber-800">安全库存差 {c.buffer_gap} 件</span>}</span>
        <span>{c.qty}</span><span>{c.lost}</span><span className="break-all">{decimal(c.total)}</span>
      </button>)}
      <div className="mt-2 rounded-lg bg-slate-50 p-3">
        <p>缺货损失 {price(row.loss_cost)} + 头程运费 {price(row.freight)} + 持有成本 {price(row.holding)}。</p>
        <p>采购货款 {price(row.purchase_amount)}，单列资金需求。{row.arrival != null && `新增采购第 ${row.arrival} 天可售。`}期末余 {row.ending} 件。</p>
        <p>{d.rate_source}。{d.options.unit_loss == null ? "缺货按售价减进价估算" : "缺货按手动估值"}，每件 {price(d.unit_loss)}，年持有费率 {d.options.annual_pct}%。</p>
        {adopt(row, "采用当前方案")}
      </div>
    </details>}
    <p className="text-slate-500">{d.options.promo_pct ? `第 ${d.options.promo_start} 天起持续 ${d.options.promo_days} 天销量变化 ${d.options.promo_pct}%` : "未叠加促销"}
      {" · "}常规运费 {price(d.standard_rate)} / 件 · {d.options.fast_days != null && `加急 ${d.options.fast_days} 天，${price(d.options.fast_rate ?? null)} / 件 · `}仅比较满足期末安全库存的方案。</p>
    <Assumptions {...props}/>
  </section>;
}
