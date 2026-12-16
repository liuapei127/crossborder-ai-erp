from collections import defaultdict
from datetime import timedelta

from pydantic import BaseModel
from sqlalchemy import select

from app.domains.sales_ads.service import SOLD
from app.models.entities import (
    SKU, AdDailyFact, CompetitorSnapshot, InventoryBalance, ProductReview, ReturnOrder,
    SalesOrder, SalesOrderItem, StocktakeItem, StocktakeSnapshot, Store,
)


class Check(BaseModel):
    hypothesis: str
    observation: str = '未取得可比记录'
    counter: str = '缺少独立反证'
    timing: str = '无法判断先后'
    gap: str
    action: str
    verdict: str = '证据不足'


MODULES = dict(stock='inventory', ads='ads', price='sales', reviews='rma',
               returns='rma', competitor='catalog', dispatch='sales')


def allowed(db, user, report):
    user.require_module_access('sales')
    user.require_store_access(report.store_id)
    wh = 'wh-fba-' + db.get(Store, report.store_id).marketplace.lower()
    return [k for k, module in MODULES.items() if user.can_access_module(module)
            and (k != 'stock' or user.can_access_warehouse(wh))
            and (k not in ('price', 'ads', 'competitor') or user.can_view_money)]


def investigate(db, user, report, row, tool):
    if tool not in allowed(db, user, report) or row not in report.ranking:
        raise PermissionError('证据范围受限')
    sid, start, end = report.store_id, report.start, report.end
    sku = db.scalar(select(SKU.id).where(SKU.sku_code == row.sku_code))
    onset = row.onset
    if not sku or not onset:
        raise ValueError('缺少可定位的异常')

    def scoped(table):
        return table.store_id == sid, table.sku_id == sku

    if tool == 'stock':
        wh = 'wh-fba-' + db.get(Store, sid).marketplace.lower()
        user.require_warehouse_access(wh)
        snap, item = StocktakeSnapshot, StocktakeItem
        points = db.execute(select(snap.posted_at, item.counted_on_hand).join(item).where(
            snap.warehouse_id == wh, item.sku_id == sku, snap.status == 'posted',
            snap.posted_at >= report.first, snap.posted_at < end + timedelta(days=1),
            item.counted_on_hand.is_not(None)).order_by(snap.posted_at)).all()
        balance = db.scalar(select(InventoryBalance).where(InventoryBalance.warehouse_id == wh,
                                                          InventoryBalance.sku_id == sku))
        zero = [d.date() for d, q in points if q == 0]
        positive = [str(d.date()) for d, q in points if q > 0 and d.date() >= onset]
        now = f'当前可用 {balance.available} 件（{balance.updated_at.date()}）' if balance else '当前余额缺失'
        return Check(hypothesis='历史缺货', observation=f'{wh} {now}；已过账零库存盘点 {list(map(str, zero)) or "未见"}',
                     timing=f'最早零库存 {zero[0]}，波动 {onset}' if zero else '当前低库存不能证明过去缺货',
                     counter=f'波动后有货盘点 {positive}' if positive else '无连续在库轨迹',
                     gap='站点仓非店铺专属；盘点仅代表时点，不能确定缺货时长',
                     verdict='待验证' if zero and zero[0] <= onset else '证据不足',
                     action='核对波动日前后 FBA 可售快照和补货到仓时间')
    if tool in ('reviews', 'returns'):
        review = tool == 'reviews'
        table = ProductReview if review else ReturnOrder
        stamp = table.created_at if review else table.requested_at
        query = select(stamp).where(*scoped(table), stamp >= report.first, stamp < end + timedelta(days=1))
        if review:
            query = query.where(table.rating <= 2)
        elif not user.can_access_warehouse('*'):
            query = query.where(table.warehouse_id.in_(user.allowed_warehouse_ids))
        dates = [t.date() for t in db.scalars(query.order_by(stamp))]
        check = Check(hypothesis='低星评价引发波动' if review else '退货问题引发波动',
                      action='按发生日复核质量问题及商品页变更', gap='仅授权记录，缺少曝光和受影响买家范围')
        if dates:
            check.observation = f'两期内{len(dates)}笔，最早 {dates[0]}'
            check.timing = f'波动 {onset}，此前 {sum(d < onset for d in dates)} 笔'
            if dates[0] > onset:
                check.counter = '已见事件均晚于波动，不能解释起点'
                check.verdict = '排除所见事件触发起跌'
            elif dates[0] < onset:
                check.verdict = '待验证'
        return check
    if tool == 'ads':
        ad = AdDailyFact
        groups = defaultdict(list)
        for fact in db.scalars(select(ad).where(*scoped(ad), ad.fact_date.between(report.first, end))):
            groups[fact.currency, fact.attribution_window].append(fact)
        check = Check(hypothesis='广告缩量', gap='归因销售额不能与总销量相减，缺少全店流量及归因成熟标记',
                      action='复查同窗口成熟报表、预算触顶和自然流量')
        notes, counters = [], []
        for (currency, window), facts in sorted(groups.items()):
            label = f'{currency} {window}'
            if len({f.fact_date for f in facts}) != report.days * 2:
                notes.append(label + ' 缺日，不能对比')
                continue
            a, b = [[f for f in facts if (f.fact_date >= start) == recent] for recent in (False, True)]
            spend = [sum(f.spend for f in group) for group in (a, b)]
            sales = [sum(f.attributed_sales for f in group) for group in (a, b)]
            notes.append(f'{label} 花费 {spend[0]}→{spend[1]}，归因销售 {sales[0]}→{sales[1]}')
            if spend[1] >= spend[0]:
                counters.append(label + ' 花费未降，不支持减投解释')
            else:
                check.verdict = '待验证'
            check.timing = f'同窗汇总，不能确认早于 {onset}'
        if notes:
            check.observation = '；'.join(notes)
        if counters:
            check.counter = '；'.join(counters)
        return check
    if tool == 'competitor':
        comp = CompetitorSnapshot
        series = defaultdict(list)
        for fact in db.scalars(select(comp).where(*scoped(comp), comp.captured_at.between(
                report.first, end)).order_by(comp.captured_at)):
            series[fact.asin, fact.currency].append(fact)
        check = Check(hypothesis='竞品降价', gap='快照不连续，缺少竞品销量和曝光', action='复查同款价格和促销生效日')
        for (_, currency), facts in series.items():
            a, b = facts[0], facts[-1]
            if a.captured_at < start <= b.captured_at:
                check.observation = f'同 ASIN {currency} {a.price}→{b.price}'
                check.timing = f'{a.captured_at} 至 {b.captured_at}，波动 {onset}'
                if b.price >= a.price:
                    check.counter = '该竞品快照未降价'
                else:
                    check.verdict = '待验证'
                break
        return check
    order, line = SalesOrder, SalesOrderItem
    fields = [order.order_date, line.ordered_qty, line.shipped_qty]
    if tool == 'price':
        fields.extend([order.currency, line.unit_price])
    lines = db.execute(select(*fields).select_from(order).join(line).where(
        order.store_id == sid, line.sku_id == sku, order.status.in_(SOLD),
        order.order_date.between(report.first, end))).all()
    if tool == 'dispatch':
        waiting = sum(q - s for d, q, s in lines if d >= start)
        return Check(hypothesis='发货受阻', observation=f'本期有效订单当前未发 {waiting} 件',
                     timing='当前履约状态，不是历史发货时间', counter='未发件也计入有效销量',
                     gap='缺少历史承诺时效和取消原因', action='按原单复查发货和取消时间')
    check = Check(hypothesis='成交价上升', gap='成交均价不代表挂牌价，缺少优惠生效记录',
                  action='核对调价时间、折扣及赠品结构')
    notes = []
    for currency in sorted({r.currency for r in lines}):
        prices = []
        for recent in (False, True):
            group = [r for r in lines if r.currency == currency and (r.order_date >= start) == recent]
            qty = sum(r.ordered_qty for r in group)
            if qty:
                prices.append(round(sum(r.unit_price * r.ordered_qty for r in group) / qty, 2))
        if len(prices) == 2:
            notes.append(f'{currency} {prices[0]}→{prices[1]}')
            if prices[1] <= prices[0]:
                check.counter = f'{currency} 成交均价未涨'
            else:
                check.verdict = '待验证'
    if notes:
        check.observation = '；'.join(notes)
        check.timing = f'两期加权均价，未确认早于 {onset}'
    return check
