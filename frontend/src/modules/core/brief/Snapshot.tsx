import { ArrowUpRight, CircleAlert } from 'lucide-react';
import { fmtMoney, fmtPct } from '@/lib/api';
import type { ProfitResp } from '../DashboardPage';

type Ad = {
  store_id:string; currency:string; spend:number; acos_pct:number|null; roas:number|null;
  attribution_window:string;
};
type Balance = {sku_code:string; warehouse_code?:string; warehouse_id:string; cover_days:number|null};
export const storeName = (id:string) => ({"store-amz-us":"美国站","store-amz-uk":"英国站"} as Record<string,string>)[id] ?? id;

export function Snapshot({balances, stockDate, profit, ads, delay, supply, watermarks}:{
  balances:Balance[]; stockDate:string; profit:ProfitResp|null; ads:{items:Ad[]; date_range:string}|null;
  delay?:string; supply:()=>void; watermarks:()=>void;
}) {
  const low = balances.filter(b => b.cover_days != null && b.cover_days < 7)
    .sort((a,b) => Number(a.cover_days) - Number(b.cover_days));
  const sampled = balances.filter(b => b.cover_days != null).length;
  const totals = Object.entries(profit?.totals_by_currency ?? {});
  return <aside className="mb-snapshot" aria-label="驾驶舱当前快照">
    <div className="mb-line"><strong>当前经营快照</strong><span>独立于归档筛选</span></div>
    <div className="mb-metric">
      <div className="mb-line"><button onClick={supply}>FBA 库存覆盖 <ArrowUpRight size={13}/></button><span>{stockDate || '日期待核'} · 参考线 7 天</span></div>
      {low.slice(0,3).map(b=><div key={b.warehouse_id+b.sku_code} className="mb-bar">
        <span title={b.warehouse_code || b.warehouse_id}>{b.sku_code}</span>
        <div><i style={{width:Math.max(0, Number(b.cover_days)/7*100)+'%'}}/></div>
        <b>{b.cover_days} 天</b>
      </div>)}
      {!low.length && <p>{sampled ? '有样本的库存均可覆盖至少 7 天' : '暂无可用销量样本'}</p>}
      {(low.length>3 || sampled<balances.length) && <small>{low.length>3 && '另有 '+(low.length-3)+' 条低覆盖　'}{sampled<balances.length && (balances.length-sampled)+' 条覆盖天数待核'}</small>}
    </div>
    <div className="mb-metric">
      <div className="mb-line"><b>近 7 天贡献利润</b><span>{profit?.recent_range || '日期待核'}</span></div>
      <div className="mb-amounts">{totals.length ? totals.map(([currency,t])=><strong key={currency}>{fmtMoney(t.contribution_profit,currency)}</strong>) : '暂无账本'}</div>
      {delay && <button className="mb-delay" onClick={watermarks}><CircleAlert size={13}/>{delay}</button>}
    </div>
    <div className="mb-metric">
      <div className="mb-line"><b>SP 广告</b><span>{ads?.date_range || '日期待核'}</span></div>
      {ads?.items?.length ? ads.items.map(a=><div className="mb-ad" key={a.store_id+a.currency+a.attribution_window}>
        <span>{storeName(a.store_id)} · {a.attribution_window}</span>
        <span>花费 {fmtMoney(a.spend,a.currency)}</span>
        <span>ACOS <b>{fmtPct(a.acos_pct)}</b>　ROAS <b>{a.roas ?? '—'}</b></span>
      </div>) : <p>暂无授权广告数据</p>}
    </div>
  </aside>
}
