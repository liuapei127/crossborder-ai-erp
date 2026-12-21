"""Operational calculations where the quantities and units are explicit in the question."""

from __future__ import annotations

import re
from decimal import Decimal as D
from math import ceil

from app.ai.schemas import AIScenarioResponse
from app.domains.procurement.service import decision_day

VALUE = r"(\d+(?:\.\d+)?)(万?)"


def amount(q, prefix, suffix=""):
    match = re.search(r"(?:" + prefix + ")" + VALUE + suffix, q)
    if match:
        return D(match[1]) * (10000 if match[2] else 1)
    return None


def supply_terms(q):
    offers = re.findall(r"单价(\d+(?:\.\d+)?)(?:美元|元)[、，,]交期(\d+)天", q)
    cover = amount(q, "现货只够|库存够", "天")
    if len(offers) == 2 and cover is not None:
        (low, late), (high, early) = sorted((D(p), D(t)) for p, t in offers)
        if early < late and low < high:
            return low, late, high, early, cover
    return None


def solve(question):
    q = re.sub(r"(?<=\d),(?=\d{3}(?!\d))|\s+", "", question)
    q = q.replace("美金", "美元")
    if re.fullmatch(
        r"(?:某(?:广告)?活动)?点击量翻倍[，,、]?订单量不变[，,、]?平均点击成本也?(?:没变|不变)"
        r"[。，,]?转化率和每单广告成本(?:分别)?怎么变[？?。]?", q
    ):
        return (
            "广告效率变化",
            "基期点击量和订单量均大于零时，转化率减半，每单广告成本翻倍。",
            "转化率 = 订单量 ÷ 点击量。点击量翻倍且平均点击成本相同，总花费翻倍，订单量不变。",
        )
    if "英镑" in q and "美元" in q and "合计" in q:
        usd = amount(q, "利润为?", "美元")
        gbp = amount(q, "利润为?", "英镑")
        fx = amount(q, "1英镑(?:兑|=|等于)", "美元")
        if usd is not None and gbp is not None and fx:
            return (
                "按指定汇率折算",
                f"合计利润 {usd + gbp * fx:.2f} 美元。",
                f"按题设汇率，{gbp} 英镑 × {fx} = {gbp * fx:.2f} 美元，再加美国站 {usd} 美元。",
            )
    if re.search("人民币|欧元|日元|英镑", q):
        return None
    currency = "美元" if "美元" in q else "元"
    if "采购预算" in q and re.search("先补|分配|优先", q):
        budget = amount(q, "采购预算(?:只有|为)?", currency)
        total = amount(q, "合计需要|总需求为?", currency)
        if budget is not None and total and budget < total:
            return (
                "有限预算补货",
                (
                    f"预算缺口 {total - budget} {currency}，可覆盖需求金额的 {budget / total:.2%}。"
                    "先保预计上架前会断货、单位采购资金能挽回贡献利润更高的商品，不按比例平摊。"
                ),
                (
                    "逐款核对日销、可售库存、有效在途、采购及上架周期。以周期需求加安全库存扣掉可用供给，"
                    "再按采购单价、起订量和整箱约束分配。先满足紧急缺口，剩余预算再补周转快的商品。"
                    f"总额不能超过 {budget} {currency}。缺各款单价、需求和库存明细，无法给出具体件数。"
                ),
            )
    if re.search("一笔订单|同一订单", q) and "取消" in q and "销量" in q:
        order, cancel = q.split("取消", 1)
        pattern = r"(\d+)件([\u4e00-\u9fa5]{1,6}?款)"
        lines, removed = re.findall(pattern, order), re.findall(pattern, cancel)
        if lines and removed:
            qty = {}
            for n, sku in lines:
                qty[sku] = qty.get(sku, 0) + int(n)
            for n, sku in removed:
                if sku not in qty or int(n) > qty[sku]:
                    raise ValueError("请核对取消件数与原订单规格数量。")
                qty[sku] -= int(n)
            units = sum(qty.values())
            return (
                "订单与件数",
                f"有效订单数 {int(units > 0)} 单，总销量 {units} 件。",
                "、".join(f"{name} {count} 件" for name, count in qty.items())
                + "。同单多规格只计一单，按各规格扣除已取消数量。",
            )
    if "净补货" in q or ("安全库存" in q and "现有可售" in q):
        rate = amount(q, "每天卖|日销|日均销量", "件")
        lead = amount(q, "上架需要|交期|采购周期", "天")
        safe = amount(q, "", "天安全库存")
        available = amount(q, "现有可售|当前可售|可售库存", "件")
        inbound = amount(q, "能上架|有效在途|确定到货", "件")
        if None not in (rate, lead, safe, available, inbound):
            demand = ceil(rate * (lead + safe))
            net = max(0, demand - available - inbound)
            return (
                "安全库存与净补货",
                f"净补货量 {net} 件。",
                (
                    f"需求为 {rate} × ({lead} + {safe}) = {demand} 件（不足一件向上取整）。"
                    f"扣除现货 {available} 件和周期内可上架的 {inbound} 件，缺口最低按零计。"
                ),
            )
    if "客单价" in q and re.search("仍为|不变|保持", q):
        before = amount(q, "订单量从|从", "单")
        after = amount(q, "降到|涨到|增至|减至", "单")
        income = amount(q, "销售额仍为|保持在|销售额为", currency)
        if before and after and income:
            a, b = income / before, income / after
            return (
                "客单价",
                f"从 {a:.2f} 变为 {b:.2f} {currency}，变化 {b - a:+.2f} {currency}，涨跌幅 {b / a - 1:+.2%}。",
                f"销售额 {income} 分别除以 {before} 和 {after} 单。",
            )
    if re.search("卖几天|断货几天|还能卖多久", q):
        rate = amount(q, "每天卖|日销", "件")
        sold, days = amount(q, "卖了|卖出", "件"), amount(q, "近|过去", "天")
        available = amount(q, "可售|可售库存|现货", "件")
        delay = amount(q, "", "天后才?能?上架")
        if not rate and sold and days:
            rate = sold / days
        if rate and available is not None:
            cover = available / rate
            text = (
                f"按日销 {rate:.2f} 件计算，可售 {available} 件约能卖 {cover:.2f} 天。"
            )
            if delay is not None:
                text += f"预计断货 {max(0, delay - cover):.2f} 天，缺约 {max(0, ceil(delay * rate - available))} 件。"
            return (
                "现货覆盖",
                text,
                "按可售库存除以日均销量估算。在途货物从实际可售时起计入。",
            )
    if "发出" in q and "签收" in q and "上架" in q:
        sent, receipt, listed = (amount(q, k, "件") for k in ("发出", "签收", "上架"))
        if None not in (sent, receipt, listed):
            return (
                "物流数量核对",
                f"发出与签收差 {sent - receipt} 件，签收与上架差 {receipt - listed} 件。",
                (
                    f"运输环节核对 {sent} − {receipt}；接收上架环节核对 {receipt} − {listed}。"
                    "分别查运单签收、仓库差异和平台接收明细，未上架不等于丢失。"
                ),
            )
    if "不合格" in q and "采购单" in q:
        ordered, delivered = amount(q, "订了|订购", "件"), amount(q, "送到|实收", "件")
        bad = amount(q, "", "件不合格")
        if None not in (ordered, delivered, bad) and ordered >= delivered >= bad:
            return (
                "采购交付",
                f"待交 {ordered - delivered} 件，合格待入库 {delivered - bad} 件，不合格 {bad} 件。",
                f"订购 {ordered} 件，已送 {delivered} 件，按实际到货扣减不合格品。良品过账后才增加可售库存。",
            )
    if "保本" in q and "ACOS" in q.upper():
        price, margin = (
            amount(q, "售价", currency),
            amount(q, "每件剩|广告前贡献", currency),
        )
        if price and margin is not None:
            return (
                "保本广告费率",
                f"保本 ACOS 为 {margin / price:.2%}。",
                f"每件广告前贡献 {margin} {currency} ÷ 售价 {price} {currency}。超过此值将耗尽该件贡献。",
            )
    if "均摊" in q and "优惠" in q and "退" in q:
        units, price, discount, qty = (
            amount(q, k, u)
            for k, u in (
                ("买了", "件"),
                ("每件", currency),
                ("优惠", currency),
                ("退", "件"),
            )
        )
        if (
            units
            and None not in (price, discount, qty)
            and qty <= units
            and units * price >= discount
        ):
            return (
                "按件退款",
                f"应退 {(price - discount / units) * qty:.2f} {currency}。",
                f"每件实付 {price} − {discount} ÷ {units}，再乘退货数量 {qty} 件。不含税费和运费。",
            )
    if "日销" in q and "投放" in q and "现货" in q:
        rate = amount(q, "每天卖|日销", "件")
        slow = amount(q, "日销降至|日销降到", "件")
        stock = amount(q, "现货", "件")
        wait = amount(q, "下一批", "天后上架")
        if rate and slow and stock and wait:
            high, low = min(stock, rate * wait), min(stock, slow * wait)
            return (
                "投放与可售库存",
                (
                    f"补货前维持原投放最多卖 {high} 件，保守投放最多卖 {low} 件。"
                    f"原投放可能断货 {max(0, wait - stock / rate):.1f} 天，保守投放可能断货 {max(0, wait - stock / slow):.1f} 天。"
                ),
                (
                    f"两种方案的潜在需求分别为 {rate * wait} 和 {slow * wait} 件，实际销售不能超过现货 {stock} 件。"
                    "维持投放可能提前售罄、浪费断货期广告费并影响后续排名。降投可节省广告费，但可能影响曝光与自然流量。"
                    "上架若再推迟，仍要预留安全库存。比较实际广告费和单件贡献后决定。"
                ),
            )
    if "广告销售额" in q and "ACOS" in q.upper():
        spend = amount(q, "广告花费|广告费", currency)
        ad_sales = amount(q, "广告销售额", currency)
        sales = amount(q, "全店销售额|总销售额", currency)
        if spend and ad_sales and sales:
            return (
                "广告效率",
                f"ACOS {spend / ad_sales:.2%}，ROAS {ad_sales / spend:.2f} 倍，TACOS {spend / sales:.2%}。",
                f"ACOS = {spend} ÷ {ad_sales}，ROAS = {ad_sales} ÷ {spend}，TACOS = {spend} ÷ {sales}。",
            )
    if "销售收入" in q and "利润率" in q and re.search("仅计|只算|仅考虑", q):
        income = amount(q, "销售收入", currency)
        parts = [
            amount(q, k) for k in ("商品成本", "平台费", "物流费", "广告费", "退款")
        ]
        if (
            income
            and None not in parts
            and not re.search("税款|人工|手续费|折扣|仓储", q)
        ):
            profit = income - sum(parts)
            return (
                "题设贡献利润",
                f"贡献利润 {profit:.2f} {currency}，利润率 {profit / income:.2%}。",
                f"按题设含物流费，{income} − "
                + " − ".join(map(str, parts))
                + f" = {profit}，再除以收入 {income}。",
            )
    if "预付" in q and "扣款" in q:
        total = amount(q, "总价|总额", currency)
        paid = amount(q, "预付", "%")
        deduction = amount(q, "扣款", currency)
        if total and paid is not None and deduction is not None and paid <= 100:
            due = total - total * paid / 100 - deduction
            return (
                "采购尾款",
                f"尚应支付 {due:.2f} {currency}。"
                if due >= 0
                else f"已多付 {-due:.2f} {currency}，需核对退款。",
                f"原价 {total} − 已预付 {total * paid / 100} − 确认扣款 {deduction} = {due} {currency}。",
            )
    if re.search("实物|在库", q) and re.search("锁定|预留", q) and "不重叠" in q:
        total = amount(q, "实物有?|在库有?", "件")
        reserved = amount(q, "其中|已锁定|预留", "件(?:已锁定|已预留|被占用)?")
        damaged = amount(q, "", "件(?:残次|损坏|次品)")
        hold = amount(q, "", "件待检") if "待检" in q else D(0)
        if None not in (total, reserved, damaged, hold):
            free = total - reserved - damaged - hold
            if free < 0:
                raise ValueError("各项扣减之和超过实物数，请核对是否有重复占用。")
            return (
                "可接单量",
                f"还能接 {free} 件。锁定、残次和待检均不计入可售。",
                f"实物 {total} − 占用 {reserved} − 残次 {damaged} − 待检 {hold} = {free} 件。",
            )

    if "空运" in q and "海运" in q:
        rate = amount(q, "日销|每天卖", "件")
        days = amount(q, "预计|现货只够|还能卖", "天(?:后断货|卖完|，)")
        fast = amount(q, "空运", "天")
        slow = amount(q, "海运", "天")
        if None not in (days, rate, fast, slow) and "上架" in q:
            gap = max(D(0), min(slow, fast) - days)
            bridge = max(D(0), slow - max(fast, days))
            qty = ceil(bridge * rate)
            return (
                "分批补货",
                f"按两种运输同日发出、上架即可售，至少空运 {qty} 件。"
                + (
                    f"但空运到达前仍有 {gap} 天空窗，需另找现货。"
                    if gap
                    else "空运可以赶在断货前上架。"
                ),
                (
                    f"从现货售完和空运上架两个时点中取较晚者。海运第 {slow} 天上架，"
                    f"需衔接 {bridge} 天，{bridge} × {rate} = {qty} 件（向上取整）。不重复计算现货覆盖期。"
                ),
            )
        sea, air = (amount(q, k + "每件", currency) for k in ("海运", "空运"))
        units = amount(q, "改空运|改走空运", "件")
        saved = amount(q, "挽回|保住", "件")
        margin = amount(q, "每件贡献利润为?|贡献利润为?", currency)
        if None not in (sea, air, units, saved, margin) and re.search(
            "扣除原海运|扣原海运", q
        ):
            extra, gain = (air - sea) * units, margin * saved
            return (
                "加急运输增量收益",
                f"按题设{'划算' if gain > extra else '不增加收益'}，净收益变化 {gain - extra:+} {currency}。",
                (
                    f"全批增量运费 ({air} − {sea}) × {units} = {extra} {currency}。"
                    f"挽回贡献 {saved} × {margin} = {gain} {currency}。原海运费已经扣除，不能重复扣减。"
                    f"若有其他费用，再从差额中扣除。"
                ),
            )

    if "供应商" in q and "拆单" in q and (terms := supply_terms(q)):
        low, late, high, early, cover = terms
        gap = max(D(0), late - max(early, cover))
        slow_gap = max(D(0), late - cover)
        fast_gap = max(D(0), early - cover)
        comparison = (
            f"仅选低价慢供方，仍有 {slow_gap} 天断货缺口。"
            f"若由快供方补足衔接量，剩余断货缺口为 {fast_gap} 天，可减少 {gap} 天。"
            if slow_gap else "仅选低价慢供方也能衔接现货，无需为防断货支付快供溢价。"
        )
        return (
            "供应商分单",
            (
                f"按交期含上架时间估算，快供方第 {early} 天可售，现货覆盖 {cover} 天，"
                f"慢供方第 {late} 天可售。{comparison}"
            ),
            (
                f"快单量约为 {gap} × 日销，向上取整。每件多付 {high - low} {currency}。"
                "若挽回的贡献利润大于快单差价、额外运费及拆单成本，且满足起订量和质量要求，可拆单。"
                "还需日销量、单件贡献和两家的实际到仓时间。"
            ),
        )
    if "净需求" in q and "整箱" in q:
        need = amount(q, "净需求为?", "件")
        minimum = amount(q, "最少接|起订量为?", "件")
        box = amount(q, "每箱", "件")
        if need is not None and minimum is not None and box:
            count = ceil(max(need, minimum) / box)
            return (
                "整箱采购",
                f"最少 {count} 箱，共 {count * box} 件。",
                f"需求 {need} 件与起订量 {minimum} 件取大值，再按每箱 {box} 件向上取整。",
            )
    if "利润率" in q and "百分点" in q and "销售额" in q:
        values = [
            D(x) * (10000 if w else 1) for x, w in re.findall(VALUE + currency, q)
        ]
        if (
            len(values) == 4
            and "销售额" in q
            and q.index("销售额") < q.index("利润")
            and values[0]
            and values[1]
        ):
            old, new = values[2] / values[0] * 100, values[3] / values[1] * 100
            return (
                "贡献利润率",
                (
                    f"贡献利润率从 {old:.2f}% 变为 {new:.2f}%，"
                    f"{'下降' if new < old else '上升'} {abs(new - old):.2f} 个百分点。"
                ),
                f"前期 {values[2]} ÷ {values[0]}，本期 {values[3]} ÷ {values[1]}，利润率之差按百分点表示。",
            )
    if "利润" in q and "其他因素" in q and "广告" in q and "退款" in q:
        before = amount(q, "利润从", currency)
        after = amount(q, "降到|降至|变为|升至", currency)
        ad = amount(q, "广告费增加", currency)
        refund = amount(q, "退款增加", currency)
        if None not in (before, after, ad, refund):
            rest = after - before + ad + refund
            return (
                "利润变动分解",
                f"其他因素合计{'拉高' if rest >= 0 else '拉低'}利润 {abs(rest):.2f} {currency}。",
                f"总变化 {after - before:+.2f}，扣除广告与退款合计影响 {-(ad + refund):+.2f}，剩余 {rest:+.2f} {currency}。",
            )
    return None


def response(values):
    title, conclusion, basis = values
    return AIScenarioResponse(
        scenario="global_copilot",
        agent_id="Agent 10",
        owner="core",
        route="erp_cross_domain",
        answer_status="answered",
        summary=f"【演示数据】按题设试算 · {title}\n\n{conclusion}\n\n{basis}",
        model_used="local-case-calculation",
        data_as_of=str(decision_day()),
        confidence=0.95,
        evidence=[
            {
                "source_type": "formula",
                "source_id": "case_math",
                "metric": title,
                "value": basis,
            }
        ],
        graph_trace=[
            {
                "node": "case_analysis",
                "status": "ok",
                "summary": "按输入数量、单位与业务约束计算，未读取业务记录。",
            }
        ],
    )
