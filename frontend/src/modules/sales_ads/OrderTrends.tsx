import { ChartCard, Metrics, Overview, Plot, Switch } from "@/components/ui/Workspace";
import { fmtMoney } from "@/lib/api";
import type { orderWeek, Queue } from "./orderQueue";

export function OrderTrends({ week, currencies, currency, onCurrency, onFilter }: {
  week: ReturnType<typeof orderWeek>;
  currencies: string[];
  currency: string;
  onCurrency: (currency: string) => void;
  onFilter: (queue: Queue) => void;
}) {
  const { days, range, rows } = week;
  if (!days.length) return null;
  const stores = [...new Set(rows.map(order => order.store_code))].join("、");
  const labels = ["已妥投", "已发货", "待发货", "待核实", "未收款", "已冻结"];
  const sums = labels.map((_, i) => days.reduce((n, d) => n + d.v[i], 0));
  const metrics = [
    { label: "有效销售额", queue: "valid", data: days.map(d => d.sales), sub: "按下单日" },
    { label: "有效订单", queue: "valid", data: days.map(d => d.count), sub: "已审核且待发、已发或妥投" },
    { label: "待发货", queue: "dispatch", data: days.map(d => d.v[2]), sub: "含部分发货" },
    { label: "待核实", queue: "verify", data: days.map(d => d.v[3]), sub: "需人工核实" },
  ] as const;
  return <Overview title="近 7 天订单趋势与指标">
    <div className="trend-scope">
      <span>{stores} · {currency} · {range} · {rows.length} 单</span>
      <Switch value={currency} options={currencies} onChange={onCurrency}/>
    </div>
    <Metrics items={metrics.map(({ label, queue, data, sub }, i) => {
      const total = data.reduce((a, b) => a + b, 0);
      return { label, data, value: i ? total + " 单" : fmtMoney(total, currency), sub,
        hint: `查看${range} · ${currency} · ${label}明细`, onClick: () => onFilter(queue) };
    })}/>
    <div className="vzPair">
      <ChartCard title="订单与销售趋势" sub="按当前检索结果统计 · 左轴为销售额，右轴为有效订单量">
        <Plot kind="trend" unit={currency} right="单" labels={["销售额","订单量"]} rows={days.map(d=>({
          name:d.name, v:[d.sales,d.count], hint:d.name+"　"+fmtMoney(d.sales,currency)+" · "+d.count+" 单"
        }))}/>
      </ChartCard>
      <ChartCard title="订单履约状态" sub="按下单日统计 · 不含取消和未配对订单">
        <Plot kind="stack" unit="单" labels={labels} palette={[1,0,2,3,4,5]}
          rows={[{name:"合计",v:sums}, ...days.filter(d=>d.v.some(Boolean)).map(d=>({name:d.name.slice(-5),v:d.v}))]}/>
      </ChartCard>
    </div>
    <details className="vzDetail"><summary>核对每日订单 · {currency}</summary>
      {days.map(d=><p key={d.name}>{d.name} · {fmtMoney(d.sales,currency)} · 有效 {d.count} 单 · 待发货 {d.v[2]} 单</p>)}
    </details>
  </Overview>;
}
