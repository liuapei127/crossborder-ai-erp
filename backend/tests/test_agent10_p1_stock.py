"""Inventory filters and V3 wrap-up checks without a model, network or database."""
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.ai.copilot import demo, intent, metrics, operations, product_context, render, stock_followup
from app.ai.copilot.context_builder import parse_stock_window
from app.ai.copilot.phrasing import aggregate_object
from app.ai.copilot.stock_selection import (
    inspection_expression, inspection_predicate, inventory_expression, select_stock,
)
from app.core.security import UserContext
from app.domains.sales_ads import service as ads_service


def _row(code, warehouse="wh-fba-us", **values):
    return dict(sku_code=code, warehouse_id=warehouse,
                stock_pool="A_LOCAL" if warehouse == "wh-sz-cn" else "B_FBA", **values)


def _selected(question, *rows):
    selection = select_stock(question, [(None, row) for row in rows])
    assert selection is not None
    return [(row["sku_code"], row["warehouse_id"]) for _, row in selection.rows]


def test_n06_slow_and_inbound_must_match_the_same_row():
    q = "这些商品里哪些滞销且在途大于0件？"
    slow = _row("SKU-A500", risk_tag="slow_moving_aging", inbound=0, cover_days=150)
    other = _row("SKU-A500", "wh-sz-cn", risk_tag="normal", inbound=3, cover_days=None)
    assert _selected(q, slow, other) == []
    assert _selected(q, dict(slow, inbound=1), other) == [("SKU-A500", "wh-fba-us")]
    assert _selected("滞销或覆盖不足7天", slow, other) == [("SKU-A500", "wh-fba-us")]
    assert inventory_expression("滞销且有次品")[1].evaluate(dict(slow, damaged=None))[0] is None
    assert inventory_expression("有次品或滞销")[1].evaluate(dict(slow, damaged=None))[0] is True
    with pytest.raises(ValueError):
        inventory_expression("滞销且有次品或有预留")


@pytest.mark.parametrize("suffix", ["？请标注在途数量。", "，标出在途", "并注明在途数量"])
def test_n07_display_request_keeps_the_coverage_filter(suffix):
    rows = [_row("SKU-A100", cover_days=3), _row("SKU-A400", "wh-fba-uk", cover_days=6),
            _row("SKU-A300", cover_days=7), _row("SKU-A100", "wh-sz-cn", cover_days=None)]
    assert _selected("这些商品哪些库存覆盖不足7天" + suffix, *rows) == [
        ("SKU-A100", "wh-fba-us"), ("SKU-A400", "wh-fba-uk"),
    ]
    assert select_stock("展示全部库存" + suffix, [(None, row) for row in rows]) is None


@pytest.mark.parametrize("op", [
    "不足", "低于", "不到", "少于", "小于", "不超过", "小于等于", "超过", "高于", "大于",
    "不少于", "不低于", "至少", "大于等于", "<=", ">=", "<", ">", "≤", "≥",
])
def test_n11_threshold_is_not_the_sales_window(op):
    q = f"这些商品按近14天销量，哪些覆盖{op}7天？"
    assert parse_stock_window(q) == {"status": "resolved", "sales_window_days": 14, "window_source": "question"}
    assert parse_stock_window(q, 7)["status"] == "ambiguous"
    assert inventory_expression(q)[1].fields == {"cover_days"}


def test_n11_no_sales_window_spillover():
    assert parse_stock_window("查近14天销量")["status"] == "not_applicable"
    assert parse_stock_window("按近14天销量测算补货，目标覆盖30天")["status"] == "not_applicable"
    assert parse_stock_window("查近14天销量并查覆盖超过7天的商品")["sales_window_days"] is None
    assert _selected("这些商品按近14天销量，哪些覆盖超过7天？",
                     _row("SKU-A300", "wh-fba-uk", cover_days=12.9),
                     _row("SKU-A100", cover_days=7)) == [("SKU-A300", "wh-fba-uk")]


def test_n12_local_coverage_is_unknown_but_inspection_can_decide_or():
    rows = [_row("SKU-A100", "wh-sz-cn", cover_days=None, inspection_hold=2),
            _row("SKU-A300", "wh-sz-cn", cover_days=None, inspection_hold=1),
            _row("SKU-A500", "wh-sz-cn", cover_days=2, inspection_hold=0),
            _row("SKU-A100", cover_days=3, inspection_hold=0),
            _row("SKU-A400", "wh-fba-uk", cover_days=None, inspection_hold=1)]
    q = "这些商品中哪些库存覆盖不足7天或有待检库存？"
    assert _selected(q, *rows) == [
        ("SKU-A100", "wh-fba-us"), ("SKU-A100", "wh-sz-cn"),
        ("SKU-A300", "wh-sz-cn"), ("SKU-A400", "wh-fba-uk"),
    ]
    assert rows[2]["cover_days"] == 2
    assert _selected("覆盖不足7天", *rows) == [("SKU-A100", "wh-fba-us")]
    assert _selected("覆盖不足7天且有待检库存", *rows) == []
    assert inventory_expression("覆盖不足7天且有待检库存")[1].evaluate(rows[0])[0] is None


def _inspection_scope():
    return dict(domain="inspection", filters=dict(sku_code=None, warehouse_id=None, store_id=None),
                inspection_pairs=[["SKU-A100", "SZ-CN"], ["SKU-A300", "SZ-CN"]])


@pytest.mark.parametrize("q", [
    "哪些商品还有次品库存至少2件的？", "其中哪些商品还有次品库存至少2件？",
    "其中哪些还有次品库存至少2件的？", "还有次品库存至少2件的？", "上述商品中次品库存至少2件",
])
def test_n08_filter_only_live_pairs_even_when_other_rows_pass(q):
    prior = _inspection_scope()
    assert stock_followup.requested(q) and operations.inspection_reference(q)
    assert operations.scope(q, {}, {"demo_scope": prior}) == prior["filters"]
    selected = product_context.inspection_selection(prior)
    codes = {member.code for member in selected.members if member.warehouse_code == "SZ-CN"}
    rows = [_row("SKU-A100", "wh-sz-cn", damaged=2), _row("SKU-A300", "wh-sz-cn", damaged=1),
            _row("SKU-A200", "wh-sz-cn", damaged=3), _row("SKU-A500", damaged=4),
            _row("SKU-A100", damaged=5)]
    scoped = operations._inspection_rows(rows, "wh-sz-cn", codes)
    expression = inspection_expression(inspection_predicate(q))[1]
    assert [row for row in scoped if expression.evaluate(row)[0]] == rows[:1]
    with pytest.raises(ValueError, match="对应关系"):
        operations._inspection_rows(rows[1:], "wh-sz-cn", codes)


@pytest.mark.parametrize("field,key", [
    ("次品库存", "damaged"), ("预留", "reserved"), ("在途", "inbound"), ("可用库存", "available"),
])
def test_n08_missing_session_and_changed_permissions_fail_closed(field, key):
    q = f"这些商品中哪些还有{field}至少2件？"
    assert operations.inspection_reference(q)
    assert inspection_predicate(q)["expression_fields"] == [key]
    with pytest.raises(ValueError, match="待检清单"):
        operations.scope(q, {}, {})
    user = UserContext("u", "u", "仓库", "warehouse", (), (), allowed_modules=("inventory",))
    assert stock_followup.answer(None, user, {}, q, []).answer_status == "clarify"
    with pytest.raises(ValueError, match="当前权限"):
        intent.operation(None, user, q, {}, {"demo_scope": _inspection_scope(), "scope": "old"},
                         ["inspection"], "inspection", None)


@pytest.mark.parametrize("q", ["次品库存至少3件", "只看次品库存至少3件的商品"])
def test_n09_standalone_quantity_has_no_product_or_previous_selection(q):
    assert not operations.inspection_reference(q)
    assert demo.product(None, None, q, set()) is None
    rows = [_row("SKU-A100", "wh-sz-cn", damaged=3), _row("SKU-A200", damaged=2),
            _row("SKU-A500", damaged=4), _row("SKU-A300", damaged=None)]
    assert _selected(q, *rows) == [("SKU-A100", "wh-sz-cn"), ("SKU-A500", "wh-fba-us")]
    predicate = inspection_expression(inspection_predicate(q))[1]
    assert [predicate.evaluate(row)[0] for row in rows] == [True, False, True, None]


def test_n10_product_scope_and_quantity_are_both_required():
    q = "只看桌面双层金属收纳架的次品库存至少2件"
    assert demo._product_name(q) == "桌面双层金属收纳架"
    assert demo._product_name(q.replace("架的", "架-黑色的")) == "桌面双层金属收纳架-黑色"
    variant = q.replace("架的", "架（黑色）的")
    assert demo._product_name(variant) == "桌面双层金属收纳架-黑色"
    assert inspection_predicate(variant)["expression_fields"] == ["damaged"]
    rows = [_row("SKU-A100", "wh-sz-cn", damaged=2), _row("SKU-A100", damaged=1),
            _row("SKU-A200", damaged=2), _row("SKU-A500", damaged=4)]
    scoped = operations._inspection_rows(rows, None, None, "SKU-A100")
    assert _selected(q, *scoped) == [("SKU-A100", "wh-sz-cn")]
    assert demo._product_name("按仓库统计桌面双层金属收纳架（黑色）的可用库存") == "桌面双层金属收纳架-黑色"


@pytest.mark.parametrize("q", [
    "按仓库统计平均可用库存", "美国站最近七天哪款商品卖得最好", "美国站最近7天哪款商品销量最高",
    "平均可用库存", "按仓库汇总最低可用库存", "哪家店铺销量最高",
])
def test_r6_statistical_modifiers_are_not_catalog_names(q):
    assert demo.product(None, None, q, set()) is None
    assert demo.product(None, None, aggregate_object(q), set()) is None


_US = "store-amz-us"
_ADS_USER = UserContext("ads", "ads", "广告", "ads", (_US,), (), allowed_modules=("ads",))


def _campaign(cid="cmp-sb-100", ad_type="SB", currency="USD", store=_US):
    return SimpleNamespace(id=cid, store_id=store, sku_id="sku-a100", ad_type=ad_type, currency=currency)


class _AdRows:
    """In-memory rows after store, SKU and campaign selection. No SQL is executed."""

    def __init__(self, *campaigns, daily=()):
        self.campaigns = campaigns
        self.daily = daily

    def execute(self, statement):
        return [(c, "SKU-A100", "US") for c in self.campaigns]

    def scalar(self, statement):
        return max((row.fact_date for row in self.daily), default=None)

    def scalars(self, statement):
        return self.daily


def _daily(cid):
    return SimpleNamespace(id="reported", campaign_id=cid, store_id=_US, sku_id="sku-a100",
                           currency="USD", attribution_window="7d_click", fact_date=ads_service.DEMO_END,
                           spend=Decimal("3"), attributed_sales=Decimal("12"), clicks=8, orders=1)


@pytest.mark.parametrize("q,filters,days,spend,sales", [
    ("美国站 SKU-A100 近 2 天 SB 投放的 ROAS 如何计算，结果是多少？", {"ad_type": "SB"}, 2, "27.43", "109.15"),
    ("美站 A100 近 6 天 cmp-sb-100 的 ACOS 怎么算？请给实际结果。", {"campaign_id": "cmp-sb-100"}, 6, "82.29", "327.43"),
])
def test_stage0_sb_alone_matches_mixed_with_visible_weekly_source(monkeypatch, q, filters, days, spend, sales):
    monkeypatch.setattr(ads_service.settings, "demo_mode", True)
    sb, sp = _campaign(), _campaign("cmp-a100", "SP")
    scope = dict(store_id=_US, sku_code="SKU-A100", days=days, scoped_end=True)
    single = ads_service.AdFacts(_AdRows(sb), _ADS_USER, **scope, **filters)
    mixed = ads_service.AdFacts(_AdRows(sb, sp, daily=[_daily(sp.id)]), _ADS_USER, **scope)
    assert single.end == mixed.end == ads_service.DEMO_END
    assert single.date_range == mixed.date_range
    assert single.sources == mixed.sources == {"V2.14 SB 周额分摊"}
    rows = single.metric_rows()
    assert rows == [r for r in mixed.metric_rows() if r["campaign_id"] == sb.id]
    assert len(rows) == 1 and (rows[0]["spend"], rows[0]["attributed_sales"]) == (spend, sales)
    plan = metrics.metric_plan(None, _ADS_USER, q, "ads", "SKU-A100", {_US}, None, {})
    assert plan.days == days and all(plan.arguments()[k] == v for k, v in filters.items())
    result = metrics.scoped_metrics(plan, dict(items=rows, sources=sorted(single.sources),
                                              date_range=single.date_range, as_of=str(single.end)))
    answer = render.metric_answer(plan, result, {"hits": []})
    assert "V2.14 SB 周额分摊" in answer["summary"]
    assert answer["answer_status"] == "partial"  # No handbook evidence was supplied.


@pytest.mark.parametrize("demo_mode,filters,campaign", [
    (False, {}, _campaign()),
    (True, {"currency": "GBP"}, _campaign()),
    (True, {"attribution_window": "14d_click"}, _campaign()),
    (True, {}, None),
    (True, {}, _campaign("cmp-other")),
    (True, {}, _campaign(ad_type="SP")),
    (True, {}, _campaign(currency="GBP")),
    (True, {}, _campaign(store="store-amz-uk")),
])
def test_stage0_no_weekly_fallback_outside_demo_scope(monkeypatch, demo_mode, filters, campaign):
    monkeypatch.setattr(ads_service.settings, "demo_mode", demo_mode)
    db = _AdRows(campaign) if campaign else _AdRows()
    facts = ads_service.AdFacts(db, _ADS_USER, _US, scoped_end=True, **filters)
    assert facts.end is None and facts.date_range is None
    assert not facts.sources and not facts.metric_rows()


def test_stage0_sb_daily_facts_win_and_unauthorized_store_is_denied(monkeypatch):
    monkeypatch.setattr(ads_service.settings, "demo_mode", True)
    sb = _campaign()
    db = _AdRows(sb, daily=[_daily(sb.id)])
    facts = ads_service.AdFacts(db, _ADS_USER, _US, ad_type="SB", scoped_end=True,
                                currency="USD", attribution_window="7d_click")
    assert not facts.sources and facts.metric_rows()[0]["spend"] == "3"
    with pytest.raises(PermissionError):
        ads_service.AdFacts(db, _ADS_USER, "store-amz-uk", scoped_end=True)


@pytest.mark.parametrize("q", [
    "英国站的 SKU-A400 最近 5 天贡献利润环比如何，头程物流费算进去了吗？",
    "英国站 SKU-A400 利润是否已经扣除头程运费？",
    "SKU-A400 毛利里头程费计入了吗？",
])
def test_stage0_profit_fee_question_bypasses_shipment(q):
    assert intent.decide(None, None, q, {}, {}) == (None, {})
    assert metrics.metric_intent(q, scoped=True, previous={}) == "profit"


def test_stage0_jp08_joint_plan_preserves_uk_profit_scope():
    q = "英国站的 SKU-A400 最近 5 天贡献利润环比如何，头程物流费算进去了吗？"
    user = UserContext("fin", "fin", "财务", "finance", ("store-amz-uk",), ())
    plan = metrics.metric_plan(None, user, q, "profit", "SKU-A400", metrics.requested_stores(q, None), None, {})
    assert plan.tool == "get_profit_breakdown" and plan.needs == ("profit_formula", "excluded")
    assert plan.arguments() == dict(store_id="store-amz-uk", sku_code="SKU-A400", days=5, currency=None)


@pytest.mark.parametrize("q", ["查 SKU-A100 头程物流运费", "估算头程运费", "在途货件延误"])
def test_stage0_logistics_requests_keep_shipment_reader(q):
    assert not intent._PROFIT_FEE.search(q)
    assert operations.TOOLS["shipment"].pattern.search(q)
    assert metrics.metric_intent(q, scoped=True, previous={}) is None
