"""Round 6 P0 deterministic tests for shared sales-window parsing and SQL semantic validation.

Zero model calls, zero mocks, zero database connections. SQL statements are passed
solely as validator inputs through the real `compile_query` compiler on unbound
SQLAlchemy Table metadata (never executed, never disguised as model outputs).
"""

from __future__ import annotations

import pytest
from sqlalchemy import column, table

from app.ai.copilot.nl2sql import normalize_question
from app.ai.copilot.sql_compiler import compile_query
from app.ai.copilot.sql_views import ADS, FINANCE, INVENTORY, SALES
from app.ai.runtime.goals import (
    _extract_sql_dimensions,
    clause_domains,
    extract_clause_goals,
    extract_restock_target_days,
    extract_sales_windows,
    has_unparseable_restock_target,
    isolate_task_clause,
    validate_sql_against_goal,
)

SALES_BASE = "SELECT sku, SUM(quantity) FROM sales GROUP BY sku"
SALES_TOP = SALES_BASE + " ORDER BY SUM(quantity) DESC LIMIT 3"
STOCK_BASE = "SELECT sku, SUM(available) FROM inventory GROUP BY sku"


def _compile(view, sql: str) -> str:
    cols = [column(key) for key in (*view.dimensions, *view.measures)]
    _, _, canonical = compile_query(sql, view, table(view.name, *cols))
    return canonical


# ---------------------------------------------------------------------------
# Shared contract: extract_sales_windows(text)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [
        ("按14天销量", [14]),
        ("按14天销量，测算补货", [14]),
        ("按14天日均销量计算", [14]),
        ("按近14天销量", [14]),
        ("按两周销量", [14]),
        ("用2周平均销量", [14]),
        ("按十四天销量", [14]),
        ("基于过去7天平均销量", [7]),
        ("按7天销量计算，再查近14天销量", [7, 14]),
        ("查近7天和近14天销量", [7, 14]),
        ("按近14天销量，测算补货，目标是30天", [14]),
        # Negative cases: non-sales-window durations must NEVER be returned.
        ("覆盖不足7天", []),
        ("补到能卖14天", []),
        ("目标覆盖30天", []),
        ("按14天补货", []),
        ("按14天目标覆盖", []),
        ("按14天归因窗口", []),
        ("14天内到货", []),
        ("预计14天售罄", []),
    ],
)
def test_r6_p0_shared_extract_sales_windows_contract(text: str, expected: list[int]):
    assert extract_sales_windows(text) == expected


def test_r6_p0_sales_basis_and_restock_target_remain_strictly_separated():
    text = "按14天销量，测算补货，补到能卖30天"
    assert extract_sales_windows(text) == [14]
    assert extract_restock_target_days(text) == [30]
    assert extract_restock_target_days("按14天销量，测算补货") == []
    assert extract_restock_target_days("按14天日均销量，测算补货") == []


# ---------------------------------------------------------------------------
# E01-E07 pure SQL validator checks
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "case_id,sales_sql,expected_sales_ok",
    [
        ("E01", SALES_TOP, True),
        ("E02", SALES_BASE, False),
        ("E03", SALES_BASE + " ORDER BY sku DESC LIMIT 3", False),
        ("E04", "SELECT SUM(quantity) FROM sales ORDER BY SUM(quantity) DESC LIMIT 3", False),
        ("E05", "SELECT sku, SUM(revenue) FROM sales GROUP BY sku ORDER BY SUM(revenue) DESC LIMIT 3", False),
    ],
)
def test_r6_p0_e01_to_e05_two_goal_sales_and_ads_validation(
    case_id: str, sales_sql: str, expected_sales_ok: bool
):
    first = "美国站近7天按 SKU 汇总销量，取前3名"
    second = "美国站近7天按 SKU 汇总广告花费，取前3名"
    goals = extract_clause_goals(f"{first}；{second}", branch="main")
    assert len(goals) == 2 and [g.sql_view for g in goals] == ["sales", "ads"]

    sales_ok, sales_reasons = validate_sql_against_goal(
        first, _compile(SALES, sales_sql), goal=goals[0]
    )
    ads_ok, ads_reasons = validate_sql_against_goal(
        second,
        _compile(ADS, "SELECT sku, SUM(spend) FROM ads GROUP BY sku ORDER BY SUM(spend) DESC LIMIT 3"),
        goal=goals[1],
    )
    assert sales_ok is expected_sales_ok, f"{case_id}: {sales_reasons}"
    assert ads_ok is True, ads_reasons


def test_r6_p0_e06_distinct_having_thresholds_and_dedupe():
    first = "按SKU汇总可用库存，筛选可用库存低于10件的商品"
    second = "按SKU汇总可用库存，筛选可用库存低于20件的商品"
    goals = extract_clause_goals(f"{first}；{second}；{first}", branch="main")
    assert [sorted(g.sql_having) for g in goals] == [
        [("sum_available", "<", "10")],
        [("sum_available", "<", "20")],
    ]


def test_r6_p0_e07_direct_sql_rejects_wrong_sort_key():
    q = normalize_question("SQL问数：美国站近7天按 SKU 汇总销量，取前3名")
    ok, reasons = validate_sql_against_goal(
        q, _compile(SALES, SALES_BASE + " ORDER BY sku DESC LIMIT 3"), view_name="sales"
    )
    assert not ok and any("排序依据" in r for r in reasons)


# ---------------------------------------------------------------------------
# A01-A12 pure SQL validator checks (including the 6 Round 5 P0 bugs)
# ---------------------------------------------------------------------------


TOP_SALES_Q = "美国站近7天按 SKU 汇总销量，取前3名"
ALL_SALES_Q = "美国站近7天按 SKU 汇总销量"
LOW_STOCK_Q = "按 SKU 汇总可用库存，筛选可用库存低于10件的商品"


@pytest.mark.parametrize(
    "case_id,question,view,sample_sql,expected_ok,reason_hint",
    [
        (
            "A01",
            TOP_SALES_Q,
            SALES,
            "SELECT sku, SUM(quantity) AS n FROM sales GROUP BY sku ORDER BY n DESC LIMIT 3",
            True,
            "",
        ),
        ("A02", TOP_SALES_Q, SALES, SALES_TOP.replace("DESC", "ASC"), False, "排序方向"),
        ("A03", TOP_SALES_Q, SALES, SALES_TOP.replace("LIMIT 3", "LIMIT 10"), False, "前 3 名"),
        (
            "A04",
            TOP_SALES_Q,
            SALES,
            "SELECT sku, day, SUM(quantity) FROM sales GROUP BY sku, day ORDER BY SUM(quantity) DESC LIMIT 3",
            False,
            "未要求的分组维度",
        ),
        (
            "A05",
            ALL_SALES_Q,
            SALES,
            SALES_BASE + " ORDER BY SUM(quantity) DESC LIMIT 1",
            False,
            "未要求条数限制",
        ),
        (
            "A06",
            TOP_SALES_Q,
            SALES,
            SALES_BASE + " HAVING SUM(quantity) > 1000 ORDER BY SUM(quantity) DESC LIMIT 3",
            False,
            "未要求的筛选条件",
        ),
        (
            "A07",
            "按 SKU 汇总可用库存总量，取前3名",
            INVENTORY,
            "SELECT sku, AVG(available) FROM inventory GROUP BY sku ORDER BY AVG(available) DESC LIMIT 3",
            False,
            "聚合方式不匹配",
        ),
        ("A08", LOW_STOCK_Q, INVENTORY, STOCK_BASE + " HAVING SUM(available) < 10.00", True, ""),
        ("A09", LOW_STOCK_Q, INVENTORY, STOCK_BASE + " HAVING SUM(available) <= 10", False, "筛选阈值不匹配"),
        (
            "A10",
            LOW_STOCK_Q,
            INVENTORY,
            STOCK_BASE + " HAVING SUM(available) < 10 AND SUM(available) > 0",
            False,
            "未要求的筛选条件",
        ),
        (
            "A11",
            "按店铺和 SKU 汇总销量",
            SALES,
            "SELECT store, SUM(quantity) FROM sales GROUP BY store",
            False,
            "缺少分组维度：SKU",
        ),
        (
            "A12",
            LOW_STOCK_Q,
            INVENTORY,
            "SELECT sku, SUM(available) AS n FROM inventory GROUP BY sku HAVING n < 10",
            True,
            "",
        ),
    ],
)
def test_r6_p0_a01_to_a12_sql_semantic_matrix(
    case_id: str, question: str, view, sample_sql: str, expected_ok: bool, reason_hint: str
):
    ok, reasons = validate_sql_against_goal(
        normalize_question(question), _compile(view, sample_sql), view_name=view.name
    )
    assert ok is expected_ok, f"{case_id}: ok={ok}, reasons={reasons}"
    if reason_hint:
        assert any(reason_hint in r for r in reasons), f"{case_id}: {reasons}"


def test_r6_p0_explicit_avg_and_mandatory_partitions_stay_accepted():
    # Explicit AVG on inventory is accepted; substituting SUM when AVG is requested is rejected.
    avg_q = "按仓库统计平均可用库存"
    ok_avg, reasons_avg = validate_sql_against_goal(
        avg_q, _compile(INVENTORY, "SELECT warehouse, AVG(available) FROM inventory GROUP BY warehouse"), view_name="inventory"
    )
    assert ok_avg, reasons_avg
    ok_sum_wrong, _ = validate_sql_against_goal(
        avg_q, _compile(INVENTORY, "SELECT warehouse, SUM(available) FROM inventory GROUP BY warehouse"), view_name="inventory"
    )
    assert not ok_sum_wrong

    # Server-enforced mandatory partitions (`currency`, `store`, `attribution_window`) are never rejected as extra dims.
    ok_sales_part, reasons_sales = validate_sql_against_goal(
        TOP_SALES_Q,
        _compile(SALES, "SELECT sku, currency, SUM(quantity) FROM sales GROUP BY sku, currency ORDER BY SUM(quantity) DESC LIMIT 3"),
        view_name="sales",
    )
    assert ok_sales_part, reasons_sales

    ok_ads_part, reasons_ads = validate_sql_against_goal(
        "美国站近7天按 SKU 汇总广告花费，取前3名",
        _compile(
            ADS,
            "SELECT sku, store, currency, attribution_window, SUM(spend) FROM ads "
            "GROUP BY sku, store, currency, attribution_window ORDER BY SUM(spend) DESC LIMIT 3",
        ),
        view_name="ads",
    )
    assert ok_ads_part, reasons_ads

    # Complete store + SKU grouping passes A11 positive control.
    ok_a11_pos, reasons_a11_pos = validate_sql_against_goal(
        "按店铺和 SKU 汇总销量",
        _compile(SALES, "SELECT store, sku, SUM(quantity) FROM sales GROUP BY store, sku"),
        view_name="sales",
    )
    assert ok_a11_pos, reasons_a11_pos

    # Store-only ranking ("哪个店最赚钱？" -> normalized "哪个店铺贡献利润最高？") keeps store dimension intact.
    ok_profit_store, reasons_profit = validate_sql_against_goal(
        normalize_question("哪个店最赚钱？"),
        _compile(
            FINANCE,
            "SELECT store, currency, SUM(profit) FROM finance GROUP BY store, currency ORDER BY SUM(profit) DESC",
        ),
        view_name="finance",
    )
    assert ok_profit_store, reasons_profit


# ---------------------------------------------------------------------------
# Round 6 supplement: SQL dimension extraction, restock target phrases,
# and singular extreme LIMIT 1 handling
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text,expected_dims",
    [
        # 1. 哪些 / 哪几款 / 哪几个 / 哪几家
        ("哪些 SKU 可用库存低于20件", frozenset({"sku"})),
        ("哪些商品的可用库存低于10件？", frozenset({"sku"})),
        ("哪几款商品销量最高", frozenset({"sku"})),
        ("哪几个 SKU 可用库存低于20件", frozenset({"sku"})),
        ("哪些仓库可用库存低于10件", frozenset({"warehouse"})),
        ("哪几家店铺贡献利润最高", frozenset({"store"})),
        # 2. 排名 / 筛选后置对象
        ("广告花费 TOP 5 的商品", frozenset({"sku"})),
        ("销量前三名的产品", frozenset({"sku"})),
        ("贡献利润最高的店铺", frozenset({"store"})),
        ("可用库存最低的仓库", frozenset({"warehouse"})),
        ("贡献利润最高的站点", frozenset({"site"})),
        ("销量最高的3款商品", frozenset({"sku"})),
        ("可用库存低于10件的店铺", frozenset({"store"})),
        # 3. 各 / 每 引导的并列多维度
        ("各仓库和SKU的可用库存", frozenset({"warehouse", "sku"})),
        ("每个仓库和SKU的可用库存", frozenset({"warehouse", "sku"})),
        ("各仓库和SKU可用库存分别是多少", frozenset({"warehouse", "sku"})),
        ("各仓库、店铺和SKU的可用库存", frozenset({"warehouse", "store", "sku"})),
        ("各店铺和每款商品的销量", frozenset({"store", "sku"})),
        # Negative controls: must never hallucinate dimensions
        ("按近7天销量汇总", frozenset()),
        ("按店铺和近7天销量汇总", frozenset({"store"})),
        ("最近七天广告总共花了多少", frozenset()),
        ("可用库存", frozenset()),
        ("深圳仓 SKU-A100 的可用库存", frozenset()),
    ],
)
def test_r6_sup_extract_sql_dimensions_positive_and_negative(
    text: str, expected_dims: frozenset[str]
):
    assert _extract_sql_dimensions(text) == expected_dims


def test_r6_sup_sql_validator_accepts_newly_extracted_dimensions():
    # Threshold SKU queries (previously blocked as extra_dims={'sku'})
    for q, threshold in (("哪些 SKU 可用库存低于20件", 20), ("哪些商品的可用库存低于10件？", 10)):
        ok, reasons = validate_sql_against_goal(
            normalize_question(q),
            _compile(INVENTORY, f"SELECT sku, SUM(available) FROM inventory GROUP BY sku HAVING SUM(available) < {threshold}"),
            view_name="inventory",
        )
        assert ok, f"{q}: {reasons}"
        ok_missing_sku, _ = validate_sql_against_goal(
            normalize_question(q),
            _compile(INVENTORY, f"SELECT SUM(available) FROM inventory HAVING SUM(available) < {threshold}"),
            view_name="inventory",
        )
        assert not ok_missing_sku, f"{q} must reject missing SKU group"

    # Post-ranking objects
    ok_ad_top5, reasons_ad = validate_sql_against_goal(
        normalize_question("广告花费 TOP 5 的商品"),
        _compile(
            ADS,
            "SELECT sku, store, currency, attribution_window, SUM(spend) FROM ads "
            "GROUP BY sku, store, currency, attribution_window ORDER BY SUM(spend) DESC LIMIT 5",
        ),
        view_name="ads",
    )
    assert ok_ad_top5, reasons_ad

    ok_sales_top3, reasons_sales = validate_sql_against_goal(
        normalize_question("销量前三名的产品"),
        _compile(SALES, "SELECT sku, currency, SUM(quantity) FROM sales GROUP BY sku, currency ORDER BY SUM(quantity) DESC LIMIT 3"),
        view_name="sales",
    )
    assert ok_sales_top3, reasons_sales

    # Multi-dimension list led by 各
    ok_wh_sku, reasons_wh_sku = validate_sql_against_goal(
        normalize_question("各仓库和SKU的可用库存"),
        _compile(INVENTORY, "SELECT warehouse, sku, SUM(available) FROM inventory GROUP BY warehouse, sku"),
        view_name="inventory",
    )
    assert ok_wh_sku, reasons_wh_sku

    # Regressions stay strictly blocked: A04 extra day and A11 missing sku
    ok_a04, reasons_a04 = validate_sql_against_goal(
        normalize_question(TOP_SALES_Q),
        _compile(SALES, "SELECT sku, day, SUM(quantity) FROM sales GROUP BY sku, day ORDER BY SUM(quantity) DESC LIMIT 3"),
        view_name="sales",
    )
    assert not ok_a04 and any("未要求的分组维度" in r for r in reasons_a04)

    ok_a11, reasons_a11 = validate_sql_against_goal(
        normalize_question("按店铺和 SKU 汇总销量"),
        _compile(SALES, "SELECT store, SUM(quantity) FROM sales GROUP BY store"),
        view_name="sales",
    )
    assert not ok_a11 and any("缺少分组维度：SKU" in r for r in reasons_a11)


@pytest.mark.parametrize(
    "clause,expected_days",
    [
        ("测算补货，覆盖到14天", [14]),
        ("测算补货，覆盖到14天？", [14]),
        ("测算补货，覆盖至两周", [14]),
        ("测算补货，能卖14天", [14]),
        ("测算补货，够卖14天", [14]),
        ("测算补货，能撑14天", [14]),
        ("测算补货，维持30天", [30]),
    ],
)
def test_r6_sup_restock_target_phrases_not_dropped_as_stock(clause: str, expected_days: list[int]):
    assert clause_domains(clause) == {"restock": "补货"}
    assert isolate_task_clause(clause, "测算补货", "restock") == clause.rstrip("？")
    assert extract_restock_target_days(clause) == expected_days
    assert has_unparseable_restock_target(clause) is False
    goals = extract_clause_goals(clause, branch="yes")
    assert len(goals) == 1 and goals[0].domain == "restock" and goals[0].target_cover_days == expected_days[0]


@pytest.mark.parametrize(
    "clause",
    [
        "测算补货，覆盖到1个月",
        "测算补货，覆盖至半个月",
        "测算补货，能卖半个月",
        "测算补货，维持1个月",
    ],
)
def test_r6_sup_restock_unparseable_target_phrases_detected(clause: str):
    assert clause_domains(clause) == {"restock": "补货"}
    assert isolate_task_clause(clause, "测算补货", "restock") == clause
    assert extract_restock_target_days(clause) == []
    assert has_unparseable_restock_target(clause) is True


@pytest.mark.parametrize(
    "stock_text",
    [
        "查A100还能卖几天",
        "覆盖不足7天",
        "可售覆盖不足7天",
        "A100够卖几天",
        "A100能撑几天",
        "A100能卖14天吗",
        "A100还能卖14天",
        "A100只能卖14天",
    ],
)
def test_r6_sup_independent_stock_coverage_questions_untouched(stock_text: str):
    assert "stock" in clause_domains(stock_text)
    assert has_unparseable_restock_target(stock_text) is False


@pytest.mark.parametrize(
    "question,view,base_sql",
    [
        (
            "哪个店最赚钱？",
            FINANCE,
            "SELECT store, currency, SUM(profit) FROM finance GROUP BY store, currency ORDER BY SUM(profit) DESC",
        ),
        (
            "美国站最近7天哪款商品销量最高",
            SALES,
            "SELECT sku, currency, SUM(quantity) FROM sales GROUP BY sku, currency ORDER BY SUM(quantity) DESC",
        ),
        (
            "可用库存最低的仓库",
            INVENTORY,
            "SELECT warehouse, SUM(available) FROM inventory GROUP BY warehouse ORDER BY SUM(available) ASC",
        ),
        (
            "贡献利润最高的店铺",
            FINANCE,
            "SELECT store, currency, SUM(profit) FROM finance GROUP BY store, currency ORDER BY SUM(profit) DESC",
        ),
    ],
)
def test_r6_sup_singular_extreme_allows_limit_none_or_one_only(question: str, view, base_sql: str):
    norm_q = normalize_question(question)
    ok_none, reasons_none = validate_sql_against_goal(norm_q, _compile(view, base_sql), view_name=view.name)
    assert ok_none, f"{question} (no LIMIT): {reasons_none}"

    ok_one, reasons_one = validate_sql_against_goal(norm_q, _compile(view, base_sql + " LIMIT 1"), view_name=view.name)
    assert ok_one, f"{question} (LIMIT 1): {reasons_one}"

    ok_three, reasons_three = validate_sql_against_goal(
        norm_q, _compile(view, base_sql + " LIMIT 3"), view_name=view.name
    )
    assert not ok_three and any("未要求条数限制" in r for r in reasons_three), f"{question} (LIMIT 3): {reasons_three}"

    # Reversed sort direction must still fail even with LIMIT 1
    wrong_dir_sql = base_sql.replace("DESC", "ASC") if "DESC" in base_sql else base_sql.replace("ASC", "DESC")
    ok_dir, reasons_dir = validate_sql_against_goal(
        norm_q, _compile(view, wrong_dir_sql + " LIMIT 1"), view_name=view.name
    )
    assert not ok_dir and any("排序方向" in r for r in reasons_dir), f"{question} (wrong dir): {reasons_dir}"


def test_r6_sup_non_singular_queries_still_reject_limit_one():
    cases = [
        (ALL_SALES_Q, SALES, SALES_BASE + " ORDER BY SUM(quantity) DESC LIMIT 1"),
        (
            "哪些商品可用库存最低",
            INVENTORY,
            "SELECT sku, SUM(available) FROM inventory GROUP BY sku ORDER BY SUM(available) ASC LIMIT 1",
        ),
        (
            "按店铺汇总贡献利润",
            FINANCE,
            "SELECT store, currency, SUM(profit) FROM finance GROUP BY store, currency ORDER BY SUM(profit) DESC LIMIT 1",
        ),
    ]
    for q, view, sql in cases:
        ok, reasons = validate_sql_against_goal(normalize_question(q), _compile(view, sql), view_name=view.name)
        assert not ok and any("未要求条数限制" in r for r in reasons), f"{q}: {reasons}"

    # "销量最高的3款商品" now explicitly requests Top 3, so LIMIT 1 is rejected for count mismatch.
    ok_top3_mismatch, reasons_top3_mismatch = validate_sql_against_goal(
        normalize_question("销量最高的3款商品"),
        _compile(SALES, "SELECT sku, currency, SUM(quantity) FROM sales GROUP BY sku, currency ORDER BY SUM(quantity) DESC LIMIT 1"),
        view_name="sales",
    )
    assert not ok_top3_mismatch and any("前 3 名" in r for r in reasons_top3_mismatch), reasons_top3_mismatch

    # Multi-clause plan scoping: singular extreme LIMIT 1 allowance must not leak to sibling A05 goal.
    goals = extract_clause_goals(f"{ALL_SALES_Q}；哪个店铺贡献利润最高", branch="main")
    assert len(goals) == 2
    ok_a05, reasons_a05 = validate_sql_against_goal(
        ALL_SALES_Q, _compile(SALES, SALES_BASE + " ORDER BY SUM(quantity) DESC LIMIT 1"), goal=goals[0]
    )
    assert not ok_a05 and any("未要求条数限制" in r for r in reasons_a05)
    ok_ext, reasons_ext = validate_sql_against_goal(
        "哪个店铺贡献利润最高",
        _compile(
            FINANCE,
            "SELECT store, currency, SUM(profit) FROM finance GROUP BY store, currency ORDER BY SUM(profit) DESC LIMIT 1",
        ),
        goal=goals[1],
    )
    assert ok_ext, reasons_ext
