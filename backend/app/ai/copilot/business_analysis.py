"""Route multi-measure reports and hypothetical cases before generic list matching."""

import re

from app.ai.registry import tool_registry
from app.core.config import settings

from . import answer_modes, case_advice, case_metrics
from . import document_reports as docs
from . import risk_reports as risk
from . import trade_reports as trade
from .analysis_scope import Report, top
from .operations import Spec, scope
from .planning import sku_codes, warehouse_ids

# Select a bounded computation, never a model-provided query or an unrestricted table.
REPORTS = {
    "经营优先级": (
        r"(?:处理|选出|跟进).{0,8}(?:件事|问题|项).*(?:紧急|断货|负责|指标)|"
        r"(?:今天|经营|公司).*(?:最紧急|最值得|优先处理|优先跟进).{0,8}(?:件事|问题|项|哪些事)",
        risk.priorities,
        "s",
    ),
    "逾期待办": (r"待办.*逾期|逾期.*待办", docs.pending, ""),
    "销售商品识别": (r"(?:对应|属于|是哪个).{0,5}SKU.*(?:卖|销量)", trade.by_name, "s"),
    "跨周出单": (r"上周.*(?:本周|这周).*出单", trade.new_products, "s"),
    "跨站销量趋势": (r"站.*站.*销量.*(?:走势|分歧|趋势)", trade.trends, "sp"),
    "订单结构": (
        r"订单.*(?:一单|多件)|已付款.*(?:没发货|未发货).*时间",
        trade.orders,
        "sp",
    ),
    "日销量变化": (
        r"每天.*(?:卖|销量).*(?:下降|少了)|逐日销量.*(?:降|变化)",
        trade.daily,
        "sp",
    ),
    "销售集中度及盈利": (
        r"销售额.*(?:前[一二三四五六七八九十\d]|最高的).*(?:利润|占)",
        trade.ranking,
        "s",
    ),
    "销售变化与筛选": (
        r"销售额.*前一天|销售额.*(?:涨|升|增长).*利润.*(?:降|减)|销量.*(?:下降|增长|上涨).*%.*(?:件|利润)",
        trade.sales_change,
        "sp",
    ),
    "利润比较": (
        r"一天利润最低|(?:从盈|由盈).*亏|贡献利润.*(?:前\d+天|上期).*(?:商品成本|平台费|各影响)",
        trade.profit_report,
        "sp",
    ),
    "广告表现筛选": (
        r"广告活动.*(?:销售额|订单).*(?:排序|降序)|花费.*(?:上涨|增长).*销售额.*下降|广告花费.*(?:前.*库存|上涨.*(?:销量|转化率))",
        risk.ads,
        "sp",
    ),
    "搜索词复核": (
        r"搜索词.*(?:没出单|无订单|零成交).*更新时间",
        risk.search_terms,
        "sp",
    ),
    "广告加预算前核对": (
        r"广告预算.*(?:提高|上调|增加).*利润.*库存|"
        r"(?:SKU-[A-Z0-9-]+|A\d{3}).*(?:适合|该不该|应该|能否|要不要|能不能|可以|建议|值得).{0,8}"
        r"(?:加投|加大投放|增加广告|提高广告|上调广告|加广告|调高广告)|"
        r"(?:SKU-[A-Z0-9-]+|A\d{3}).*(?:加投|广告预算.{0,6}(?:增加|提高|上调|加)|(?:增加|上调|提高)广告预算)"
        r".*(?:吗|如何|风险|建议|合适|合理|怎么样)",
        risk.budget,
        "sp",
    ),
    "分仓可售量": (
        r"海外仓.*(?:撑不到|另一个)|账面.*可售.*(?:为零|为0)|(?:没卖|零销量).*仓.*货|中转仓.*(?:能供|销售)",
        risk.balances,
        "spw",
    ),
    "补货试算": (
        r"(?:建议补|补多少).*?(?:日均|备货|有效在途)|"
        r"(?:SKU-[A-Z0-9-]+|A\d{3}).{0,10}(?:(?:该不该|要不要|是否应该)补货|"
        r"补货?\d+件(?:是否(?:合理|合适|值得)|(?:合理|合适|值得)吗))[？?。]?$",
        risk.replenishment,
        "spw",
    ),
    "头程及到仓核对": (
        r"在途.*(?:上架前|没有预计|能上架|缺口各)|货件.*(?:签收|接收|逾期)|断货风险.*逾期.*货件",
        risk.logistics,
        "spw",
    ),
    "采购与供应商核对": (
        r"补货建议.*(?:转成|转单)|采购单.*(?:承诺|未到齐).*逾期|供应商.*(?:准时率|次品率)",
        docs.purchase,
        "w",
    ),
    "请款进度": (r"请款单.*(?:等待时间|等待天数|等审批|没有付款)", docs.payments, "w"),
    "售后核对": (
        r"退款金额.*(?:原订单|最高)|退货原因.*(?:集中|占)|退款.*退件.*入库|退件.*签收.*质检",
        docs.returns,
        "s",
    ),
}


def select_report(q):
    if re.search(
        r"手册|知识库|制度|SOP|否则|然后再查|上面那|上轮|这些商品|那些商品|"
        r"\d[\d,.]*\s*万?(?:美元|英镑|元)|利润率",
        q,
        re.IGNORECASE,
    ):
        return None
    text = re.sub(r"\s+", "", q)
    return next(
        (
            k
            for k, (pattern, _, _) in REPORTS.items()
            if re.search(pattern, text, re.IGNORECASE)
        ),
        None,
    )


@tool_registry.register(
    name="copilot_business_analysis",
    domain="core",
    owner="core",
    description="按原始问题和授权范围核对运营、销售、供应链、广告与财务指标",
)
def read(db, user, question, sku_code=None, store_id=None, warehouse_id=None):
    key = select_report(question)
    if not key or not user.explicit_identity:
        raise PermissionError("请先确认员工身份和业务范围。")
    pattern, fn, scopes = REPORTS[key]
    spec = Spec("business_analysis", key, re.compile(pattern), "", False, scopes)
    c = Report(db, user, re.sub(r"\s+", "", question), sku_code, store_id, warehouse_id)
    c.validate(spec)
    fn(c)
    return c.result(spec)


def handle(db, user, params, q, permission_error):
    if not settings.copilot_demo_router or len(q) > 500 or not user.explicit_identity:
        return None
    from . import intent, nl2sql

    if (
        intent.WRITE.search(q.rstrip("。！! "))
        or case_advice.UNSAFE.search(q)
        or re.search(
            "否则|如果.*(?:则|就查)|上轮|这些商品|那几款|刚才|手册|知识库|制度|SOP|公司规定|根据规定|按规定|依据哪|"
            "然后再?查|另外(?:再|帮我)?查|同时再查|再帮我查|[；;]",
            q,
            re.IGNORECASE,
        )
    ):
        return None
    report = select_report(q)
    if not report and nl2sql.requested(q, params) and re.search(r"按|汇总|分组|排序|排名", q):
        # Two numbers can be a date range and a threshold, not a hypothetical case.
        return None
    if report == "广告加预算前核对" and re.search(r"审批流程|谁来审批|谁审批|要谁批|找谁|谁负责批准", q):
        return None
    case = not report and case_advice.requested(q)
    if not report and not case:
        return None
    if denial := permission_error(db, user, q, params.get("sku_code")):
        return intent.local(denial, denied=True)
    try:
        if case:
            if re.search(
                r"否则|手册|SOP|申请权限|查一下|帮我查|系统里|上轮|刚才|这些商品",
                q,
                re.IGNORECASE,
            ):
                return None
            if sku_codes(q) and not re.search("要看哪些|批准前|假设|按这个速度", q):
                return None
            if calculation := case_metrics.solve(q):
                result = case_metrics.response(calculation)
                if calculation[0] in answer_modes.TRADEOFFS or answer_modes.JUDGMENT.search(q):
                    return answer_modes.review(db, user, q, result, hypothetical=True)
                return result
            if settings.channel_status not in ("bailian_demo", "bailian", "mock"):
                return None
            result = case_advice.answer(db, user, q)
            result.answer_mode = "knowledge"
            return result
        if report == "跨站销量趋势":
            from .metrics import requested_stores

            for store in requested_stores(q, None):
                user.require_store_access(store)
            if (
                params.get("store_id")
                or params.get("warehouse_id")
                or len(sku_codes(q)) > 1
            ):
                raise ValueError("请取消单店或单仓限制，并一次比较同一商品的销量走势。")
            chosen = {"sku_code": next(iter(sku_codes(q)), params.get("sku_code"))}
        elif (
            report == "分仓可售量"
            and len(warehouse_ids(q)) > 1
            and not params.get("warehouse_id")
        ):
            whs = warehouse_ids(q)
            for wh in whs:
                user.require_warehouse_access(wh)
            chosen = {
                "sku_code": next(iter(sku_codes(q)), None),
                "store_id": params.get("store_id"),
            }
            if (
                not chosen["sku_code"]
                or len(sku_codes(q)) > 1
                or params.get("sku_code") not in (None, chosen["sku_code"])
            ):
                raise ValueError("请明确一个需要比较的商品。")
        else:
            chosen = scope(q, params, {})
        result = tool_registry.invoke(
            "copilot_business_analysis", db=db, user=user, question=q, **chosen
        )
        if report == "经营优先级":
            count = min(top(re.sub(r"\s+", "", q)), len(result.evidence))
            return answer_modes.review(db, user, q, result, count=count)
        if report == "广告加预算前核对" or answer_modes.JUDGMENT.search(q):
            return answer_modes.review(db, user, q, result)
        return result
    except PermissionError as exc:
        return intent.local(str(exc), denied=True)
    except ValueError as exc:
        return intent.local(str(exc))
    except ArithmeticError:
        return intent.local("请核对试算单位、数量和分母，无法按当前条件计算。")
