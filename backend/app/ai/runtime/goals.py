"""Structured business goal specification, time-parameter separation, and plan completeness checks.

Separates distinct business semantics:
- sales_window_days: historical sales lookback window (e.g., 7/14/30d for coverage or sales)
- condition_threshold: threshold inside the inventory condition predicate (handled by Rule)
- target_cover_days: replenishment target coverage horizon (e.g., 30d; unsupported values clarify)
- per-branch / per-goal scopes: SKU, store, warehouse, metric, filters, grouping/ranking

Ensures completeness checks never rely solely on tool names (e.g., completing 7d sales does
not cover a 14d sales goal in the same branch; completing SKU-A100 does not cover SKU-A200).
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Literal

from app.ai.copilot import demo, intent, nl2sql
from app.ai.copilot.context_builder import parse_stock_window
from app.ai.copilot.metrics import requested_stores
from app.ai.copilot.operations import TOOLS
from app.ai.copilot.planning import GUIDANCE, STOCK, STOCK_AGE, sku_codes, warehouse_ids
from app.ai.copilot.sql_views import ADS, FINANCE, INVENTORY, SALES

SUPPORTED_STOCK_WINDOWS = frozenset({7, 14, 30})
SUPPORTED_RESTOCK_TARGET_DAYS = frozenset({30})

GoalBranch = Literal["scope", "yes", "no", "main"]
GoalCheckStatus = Literal["completed", "not_triggered", "failed_or_blocked", "partial_evidence", "missing"]

SIGNALS = {
    "todos": demo.TODO_REQUEST,
    "stock": STOCK,
    "restock": re.compile("补货|备货|进货|补多少"),
    "sales": re.compile("销量|卖|销售|成交"),
    "ads": re.compile("广告|投放|ACOS|ROAS", re.IGNORECASE),
    "returns": re.compile("售后|退款|退货"),
    "profit": re.compile("利润|赚|盈亏|毛利|亏损"),
    "logistics": re.compile("延误|物流|ETA|到仓|在途", re.IGNORECASE),
    "joint": GUIDANCE,
    "policy": re.compile("规则|凭证|流程|制度|政策|手册|SOP|规范|权限|如何|怎么|资料|审批", re.IGNORECASE),
    "brief": re.compile("晨报|经营|生意|概览|风险"),
}
RANK = re.compile(r"第([一二三四五六七八九1-9])(?:名|个|款|行)")
PURE_STOCK = re.compile(r"库存|可用|可售|在途|在路上|到仓|断货|缺货|库龄|滞销|积压|覆盖|售罄|够卖|能卖|能撑")
PURE_SALES = re.compile(r"销量|销售额|销售(?:情况|趋势|表现|异常|数据)?|成交|卖了|卖得")
PURE_LOGISTICS = re.compile(r"延误|物流|ETA|货件", re.IGNORECASE)
PURE_BRIEF = re.compile(r"晨报|经营早报|经营概览|经营风险")
COMPOSITE_CONNECTOR = re.compile(
    r"[；;。！？?\n]|并且|而且|同时|另外|以及|然后|顺便|(?<!否)并(?=\s*(?:查|看|算|测|列|核|给|帮))|"
    r"再(?=\s*(?:查|看|算|测|列|核|给|帮))|(?<!不)[和与、]"
)
BENIGN_WRAPPER = re.compile(
    r"(?:请|帮我|帮忙|麻烦|给我|替我|就|才|则|那么|再|去|先|一下|一下子|当前|现有|目前|的|在|"
    r"查一下|查看|查询|查查|查|看看|看下|看一下|看|列出|展示|显示|核对|计算|测算|[\s，,。；;：:？?！!、])+"
)
_DOMAIN_LABELS = (
    ("stock", "库存"),
    ("sales", "销量"),
    ("restock", "补货"),
    ("todos", "待办"),
    ("quotes", "供应商报价"),
    ("orders", "待发货订单"),
    ("rate", "汇率"),
    ("ads", "广告"),
    ("profit", "利润"),
    ("returns", "退货售后"),
    ("logistics", "物流延误"),
    ("policy", "制度手册"),
    ("brief", "经营晨报"),
)
_DOMAIN_LABEL_MAP = dict(_DOMAIN_LABELS)

# Explicit lookback sales window (e.g. "近14天", "最近7天销量", "过去两周", "近1周")
_SALES_WINDOW_RE = re.compile(
    r"(?:最近|近|过去)\s*([\d零一二两三四五六七八九十]+)\s*(天|日|个?周|星期)(?!\s*(?:点击|归因|浏览))"
)
# Explicit sales-basis phrase where "近" may be omitted (e.g. "按14天销量", "用两周日均销量").
# Strictly scoped to basis introducer + day/week count + sales noun so arbitrary "N天" never matches.
_SALES_BASIS_WINDOW_RE = re.compile(
    r"(?:按照?|用|以|基于)\s*(?:最近|近|过去)?\s*([\d零一二两三四五六七八九十]+)\s*(天|日|个?周|星期)"
    r"(?!\s*(?:点击|归因|浏览))(?=\s*(?:的)?(?:日均|平均)?销量)"
)
# Explicit lookback sales basis phrase (e.g. "按近14天销量", "用过去两周日均销量计算的")
_SALES_BASIS_PHRASE_RE = re.compile(
    r"(?:按照?|用|以|基于)\s*(?:最近|近|过去)?\s*[\d零一二两三四五六七八九十]+\s*(?:天|日|个?周|星期)"
    r"(?:的)?(?:日均|平均)?销量(?:计算|算|估算|预计|预估)?的?"
)
_SALES_BASIS_CHUNK_RE = re.compile(
    r"^\s*(?:按照?|用|以|基于)\s*(?:最近|近|过去)?\s*[\d零一二两三四五六七八九十]+\s*(?:天|日|个?周|星期)"
    r"(?:的)?(?:日均|平均)?销量(?:计算|算|估算|预计|预估)?的?\s*$"
)
# Explicit replenishment target cover horizon (e.g. "测算14天的补货量", "目标覆盖14天", "目标是14天",
# "目标覆盖天数为14天", "补到能卖14天", "补货至覆盖两周").
_RESTOCK_TARGET_PATTERNS = (
    re.compile(
        r"(?:目标(?:覆盖)?(?:天数|周期)?|覆盖目标)\s*(?:为|是|定为|设为|调整为|改为|按|[：:])?\s*"
        r"([\d零一二两三四五六七八九十百]+)\s*(天|日|个?周|星期)"
    ),
    re.compile(
        r"(?:补|备|进)(?:货)?\s*(?:到|至|足|满)\s*(?:能卖|够卖|能撑|覆盖|维持|撑|卖|用)?\s*"
        r"([\d零一二两三四五六七八九十百]+)\s*(天|日|个?周|星期)"
    ),
    re.compile(
        r"(?:能卖|够卖|能撑|维持|覆盖至|覆盖到)\s*([\d零一二两三四五六七八九十百]+)\s*(天|日|个?周|星期)"
    ),
    re.compile(
        r"(?:测算|计算|按|补货?|备货|进货)\s*([\d零一二两三四五六七八九十百]+)\s*(天|日|个?周|星期)"
        r"(?!\s*(?:的)?(?:日均|平均)?销量(?!覆盖))(?:的)?(?:补货|备货|进货|需求|用量|销量覆盖|覆盖)?"
    ),
    re.compile(
        r"([\d零一二两三四五六七八九十百]+)\s*(天|日|个?周|星期)(?:的)?(?:补货量?|备货量?|进货量?|补货测算|补货建议)"
    ),
)
_RESTOCK_TARGET_PHRASE_RE = re.compile(
    r"(?:目标(?:覆盖)?(?:天数|周期)?|覆盖目标)\s*(?:为|是|定为|设为|调整为|改为|按|[：:])?\s*"
    r"(?:[\d零一二两三四五六七八九十百半几多]+)\s*(?:个?月|个?周|星期|天|日)"
    r"|(?:补|备|进)(?:货)?\s*(?:到|至|足|满)\s*(?:能卖|够卖|能撑|覆盖|维持|撑|卖|用)?\s*"
    r"(?:[\d零一二两三四五六七八九十百半几多]+)\s*(?:个?月|个?周|星期|天|日)"
    r"|(?<![还只])(?:覆盖至|覆盖到|能卖|够卖|能撑|维持)\s*"
    r"(?:[\d零一二两三四五六七八九十百半]+)\s*(?:个?月|个?周|星期|天|日)(?!\s*(?:吗|呢|么))"
)
_RESTOCK_TARGET_CUE_RE = re.compile(
    r"(?:目标(?:覆盖)?(?:天数|周期)?|覆盖目标)\s*(?:为|是|定为|设为|调整为|改为|按|[：:])?\s*[^\s，,。；;]+"
    r"|(?:补|备|进)(?:货)?\s*(?:到|至|足|满)\s*(?:能卖|够卖|能撑|覆盖|维持|撑|卖|用)?\s*[^\s，,。；;]+"
    r"|(?<![还只])(?:覆盖至|覆盖到|能卖|够卖|能撑|维持)\s*"
    r"(?:[\d零一二两三四五六七八九十百半]+)\s*(?:个?月|个?周|星期|天|日)(?!\s*(?:吗|呢|么))"
)
# Segment splitters for enumerating distinct goals inside one clause.
_MAJOR_SPLIT = re.compile(
    r"[；;。！？?\n]|(?:并且|而且|同时|另外|以及|然后|顺便)|"
    r"(?<!否)并(?=\s*(?:查|看|算|测|列|核|给|帮))|"
    r"再(?=\s*(?:查|看|算|测|列|核|给|帮))"
)
_COORD_SPLIT = re.compile(r"(?<!不)[和与、及]")
_FILTER_MARKERS = (
    ("待检", "inspection_hold"),
    ("次品", "damaged"),
    ("预留", "reserved"),
    ("延误", "delayed"),
    ("断货", "stockout"),
    ("滞销", "slow_moving"),
    ("未读", "unread"),
)
_STORE_LABELS = {"store-amz-us": "美国站", "store-amz-uk": "英国站"}
_WAREHOUSE_LABELS = {"wh-fba-us": "美西仓", "wh-fba-uk": "英国仓", "wh-sz-cn": "深圳仓"}
_SQL_DIM_LABELS = {
    "sku": "SKU",
    "day": "日期",
    "store": "店铺",
    "site": "站点",
    "warehouse": "仓库",
    "currency": "币种",
    "channel": "履约方式",
    "attribution_window": "归因窗口",
}
_SQL_METRIC_LABELS = {
    "quantity": "销量",
    "revenue": "销售额",
    "shipped": "已发货件数",
    "spend": "广告花费",
    "attributed_sales": "广告归因销售额",
    "clicks": "点击次数",
    "orders": "广告订单数",
    "available": "可用库存",
    "on_hand": "在库数量",
    "inbound": "在途数量",
    "reserved": "预留数量",
    "damaged": "次品数量",
    "inspection_hold": "待检数量",
    "profit": "贡献利润",
    "refund": "退款",
    "cogs": "商品成本",
    "platform_fee": "平台费",
}
_SQL_VIEW_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("finance", re.compile(r"成本|利润|采购价|平台费|毛利|进价|退款|账本|财务|入账|profit|cogs|cost", re.I)),
    ("ads", re.compile(r"广告|点击|归因|投放|spend|clicks|acos|roas", re.I)),
    ("inventory", re.compile(r"库存|仓库|可用|可售|在库|在途|待检|次品|预留|inventory|stock", re.I)),
    ("sales", re.compile(r"销售|销量|订单|成交|发货|sales|revenue", re.I)),
)
_SQL_METRIC_PATTERNS: dict[str, tuple[tuple[str, re.Pattern[str]], ...]] = {
    "sales": (
        ("revenue", re.compile(r"销售额|营收|成交额|销售金额|收入|revenue", re.I)),
        ("quantity", re.compile(r"销量|件数|卖出|卖了|销售量|quantity", re.I)),
        ("shipped", re.compile(r"已发货|发货件数|发货量|shipped", re.I)),
    ),
    "ads": (
        ("attributed_sales", re.compile(r"归因销售|广告销售|attributed_sales", re.I)),
        ("spend", re.compile(r"花费|消耗|支出|广告费|费用|spend", re.I)),
        ("clicks", re.compile(r"点击|clicks", re.I)),
        ("orders", re.compile(r"广告订单|出单|orders", re.I)),
    ),
    "inventory": (
        ("available", re.compile(r"可用|可售|available", re.I)),
        ("on_hand", re.compile(r"在库|on_hand", re.I)),
        ("inbound", re.compile(r"在途|inbound", re.I)),
        ("reserved", re.compile(r"预留|reserved", re.I)),
        ("damaged", re.compile(r"次品|damaged", re.I)),
        ("inspection_hold", re.compile(r"待检|inspection_hold", re.I)),
    ),
    "finance": (
        ("profit", re.compile(r"贡献利润|利润|profit", re.I)),
        ("revenue", re.compile(r"销售额|收入|营收|revenue", re.I)),
        ("refund", re.compile(r"退款|refund", re.I)),
        ("cogs", re.compile(r"成本|进价|cogs", re.I)),
        ("platform_fee", re.compile(r"平台费|platform_fee", re.I)),
    ),
}
_SQL_VIEW_REQUIRED_DIMS: dict[str, frozenset[str]] = {
    view.name: frozenset(view.required) for view in (SALES, INVENTORY, ADS, FINANCE)
}
_SQL_POST_DIM_CUE = (
    r"(?:(?:前|后|倒数|top)\s*[\d零一二两三四五六七八九十]+(?:\s*(?:名|个|款|家|条))?"
    r"|第[\d零一二两三四五六七八九十]+(?:名|个|款|家)?"
    r"|最[高低多少好差]|最[赚挣]钱|排行|排名"
    r"|(?:低于|不足|不到|小于|高于|超过|大于|小于等于|不超过|不高于|大于等于|不少于|不低于|等于|<=|>=|≤|≥|<|>|=)\s*-?\d+(?:\.\d+)?\s*(?:件|个|元|块|美元|英镑|%)?"
    r")"
)
_SQL_POST_DIM_GAP = r"\s*(?:的\s*)?(?:[\d零一二两三四五六七八九十]+\s*(?:个|款|家|名|条)\s*)?"
_SQL_DIM_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "sku",
        re.compile(
            r"(?:按|分|各|每(?:个|款)?|哪个|哪款|哪些|哪几(?:个|款)?)\s*(?:SKU(?!-)|商品|产品)"
            r"|(?:SKU|商品|产品)(?:维度|汇总|分组|排行|排名)"
            rf"|{_SQL_POST_DIM_CUE}{_SQL_POST_DIM_GAP}(?:SKU(?!-)|商品|产品)",
            re.I,
        ),
    ),
    ("day", re.compile(r"(?:按|分)\s*(?:日期|天|日)|每[天日]|分日|按天|日趋势")),
    (
        "store",
        re.compile(
            r"(?:按|分|各|每家?|哪个|哪家|哪些|哪几家?)\s*(?:店铺|店(?![面长员]))"
            rf"|{_SQL_POST_DIM_CUE}{_SQL_POST_DIM_GAP}(?:店铺|店(?![面长员]))",
            re.I,
        ),
    ),
    (
        "site",
        re.compile(
            r"(?:按|分|各|每个?|哪个|哪些|哪几个?)\s*站点"
            rf"|{_SQL_POST_DIM_CUE}{_SQL_POST_DIM_GAP}站点",
            re.I,
        ),
    ),
    (
        "warehouse",
        re.compile(
            r"(?:按|分|各|每个?|哪个|哪些|哪几个?)\s*仓库?"
            rf"|{_SQL_POST_DIM_CUE}{_SQL_POST_DIM_GAP}仓库?",
            re.I,
        ),
    ),
    ("currency", re.compile(r"(?:按|分|各)\s*币种")),
    ("channel", re.compile(r"(?:按|分|各)\s*(?:履约方式|履约|渠道)")),
    ("attribution_window", re.compile(r"(?:按|分|各)\s*归因窗口")),
)
_SQL_DIM_CLAUSE_RE = re.compile(
    r"(?:按照?|分|各|每(?:个|款|家)?|哪些|哪几(?:个|款|家)?)\s*([^，,。；;？?！!]+?)"
    r"(?=\s*(?:分别|汇总|统计|分组|排行|排名|排序|降序|升序|从高到低|从低到高|倒序|"
    r"列出|查询|查看|看|查|展示|显示|计算|求和|筛选|取前|取后|前\s*[\d零一二两三四五六七八九十]+|"
    r"后\s*[\d零一二两三四五六七八九十]+|"
    r"的(?:销量|销售额|销售|营收|广告|花费|点击|订单|库存|可用|可售|在库|在途|待检|次品|预留|利润|贡献利润|毛利|成本|退款|平台费)|"
    r"销量|销售额|营收|广告|花费|点击|订单|库存|可用|可售|在库|在途|待检|次品|预留|贡献利润|利润|毛利|成本|退款|平台费|$))",
    re.I,
)
_SQL_DIM_EXACT_TOKENS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("sku", re.compile(r"(?:各|每(?:个|款)?|哪个|哪款|哪些|哪几(?:个|款)?)?\s*(?:SKU(?!-)|商品|产品)", re.I)),
    ("day", re.compile(r"(?:各|每)?\s*(?:日期|天|日)")),
    ("store", re.compile(r"(?:各|每家?|哪个|哪家|哪些|哪几家?)?\s*(?:店铺|店(?![面长员]))")),
    ("site", re.compile(r"(?:各|每个?|哪个|哪些|哪几个?)?\s*站点")),
    ("warehouse", re.compile(r"(?:各|每个?|哪个|哪些|哪几个?)?\s*仓库?")),
    ("currency", re.compile(r"(?:各)?\s*币种")),
    ("channel", re.compile(r"(?:各)?\s*(?:履约方式|履约|渠道)")),
    ("attribution_window", re.compile(r"(?:各)?\s*归因窗口")),
)
_SQL_SINGULAR_EXTREME_RE = re.compile(
    r"(?:哪个|哪家|哪款|哪一?(?:个|家|款))\s*(?:店铺|店(?![面长员])|站点|仓库?|SKU(?!-)|商品|产品)"
    r"[^，,。；;？?！!]{0,24}?(?:最[高低多少好差]|最[赚挣]钱)"
    r"|(?:最[高低多少好差]|最[赚挣]钱)\s*的\s*(?:店铺|店(?![面长员])|站点|仓库?|SKU(?!-)|商品|产品)",
    re.I,
)
_SQL_AVG_CUE_RE = re.compile(r"(?<!日)(?<!月)(?:平均|均值|均价|AVG\s*\()", re.I)
_SQL_MIN_CUE_RE = re.compile(r"(?:最小值|最低值|最小\s*(?:可用|可售|在库|库存)|MIN\s*\()", re.I)
_SQL_MAX_CUE_RE = re.compile(r"(?:最大值|最高值|最大\s*(?:可用|可售|在库|库存)|MAX\s*\()", re.I)
_SQL_LIMIT_RE = re.compile(
    r"(?:取|列出|展示|看|查)?\s*(?:前|top|TOP)\s*([\d零一二两三四五六七八九十]+)\s*(?:名|个|条|款|行)?|"
    r"(?:取|列出|展示|看|查)?\s*(?:后|倒数)\s*([\d零一二两三四五六七八九十]+)\s*(?:名|个|条|款|行)?|"
    r"(?:最[高低多少好差])\s*的?\s*([\d零一二两三四五六七八九十]+)\s*(?:个|名|款|家|条)",
    re.I,
)
_SQL_ASC_RE = re.compile(r"最低|最少|最差|倒数|升序|从低到高|最小|后\s*[\d零一二两三四五六七八九十]+\s*(?:名|个|条|款)")
_SQL_DESC_RE = re.compile(
    r"最高|最多|最好|前\s*[\d零一二两三四五六七八九十]+\s*(?:名|个|条|款)|top\s*\d+|降序|从高到低|最大|排行|排名",
    re.I,
)


@dataclass(frozen=True)
class BusinessGoal:
    branch: GoalBranch
    domain: str
    label: str
    sku_codes: frozenset[str] = frozenset()
    store_ids: frozenset[str] = frozenset()
    warehouse_ids: frozenset[str] = frozenset()
    sales_window_days: int | None = None
    target_cover_days: int | None = None
    metric: str | None = None
    filters: frozenset[str] = frozenset()
    grouping_or_ranking: str | None = None
    sql_view: str | None = None
    sql_metrics: frozenset[str] = frozenset()
    sql_metric_aggs: frozenset[tuple[str, str]] = frozenset()
    sql_dimensions: frozenset[str] = frozenset()
    sql_sort: str | None = None
    sql_limit: int | None = None
    sql_order_expr: str | None = None
    sql_having: frozenset[tuple[str, str, str]] = frozenset()
    source_clause: str = ""


@dataclass(frozen=True)
class GoalEvaluation:
    goal: BusinessGoal
    status: GoalCheckStatus
    task_id: int | None = None
    note: str = ""


_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _parse_number(raw: str) -> int | None:
    text = raw.strip()
    if not text:
        return None
    if text.isdecimal():
        return int(text)
    if text in _CN_DIGITS:
        return _CN_DIGITS[text]
    if "百" in text:
        hundreds, _, rest = text.partition("百")
        h = _CN_DIGITS.get(hundreds, 1) if hundreds else 1
        tail = _parse_number(rest) if rest else 0
        return None if tail is None else h * 100 + tail
    if "十" in text:
        tens, _, ones = text.partition("十")
        t = _CN_DIGITS.get(tens, 1) if tens else 1
        o = _CN_DIGITS.get(ones, 0) if ones else 0
        if ones and ones not in _CN_DIGITS:
            return None
        return t * 10 + o
    return None


def _unit_days(count: int, unit: str) -> int:
    return count * 7 if unit in ("周", "个周", "星期") else count


def extract_sales_windows(text: str) -> list[int]:
    """Extract ordered, deduplicated historical lookback day windows (days or weeks).

    Also recognizes omitted-'近' windows strictly inside explicit sales-basis phrases
    (e.g. "按14天销量" -> [14], "用两周日均销量" -> [14]). Arbitrary "N天" tokens such as
    "覆盖不足7天", "补到能卖14天", or "目标覆盖30天" are never returned.
    """
    normalized = demo.normalize_period(text)
    hits: list[tuple[int, int]] = []
    for pattern in (_SALES_WINDOW_RE, _SALES_BASIS_WINDOW_RE):
        for match in pattern.finditer(normalized):
            count = _parse_number(match.group(1))
            if count is None:
                continue
            hits.append((match.start(), _unit_days(count, match.group(2))))
    hits.sort(key=lambda item: item[0])
    seen: list[int] = []
    for _, days in hits:
        if days not in seen:
            seen.append(days)
    return seen


def extract_periods(text: str) -> set[str]:
    """Extract normalized N-day window specs from a clause (string form for backward compatibility)."""
    return {str(d) for d in extract_sales_windows(text)}


def extract_restock_target_days(text: str) -> list[int]:
    """Extract replenishment target cover days strictly separated from lookback sales windows."""
    normalized = demo.normalize_period(text)
    # Remove explicit lookback/basis phrases ("按近14天销量", "按14天销量") first so they are
    # never mistaken for target cover days.
    stripped = _SALES_BASIS_PHRASE_RE.sub(" ", _SALES_WINDOW_RE.sub(" ", normalized))
    seen: list[int] = []
    for pattern in _RESTOCK_TARGET_PATTERNS:
        for match in pattern.finditer(stripped):
            count = _parse_number(match.group(1))
            if count is None:
                continue
            days = _unit_days(count, match.group(2))
            if days not in seen:
                seen.append(days)
    return seen


def has_unparseable_restock_target(text: str) -> bool:
    """Detect an explicit restock target phrase whose day count cannot be cleanly parsed."""
    if not text.strip():
        return False
    normalized = demo.normalize_period(text)
    stripped = _SALES_BASIS_PHRASE_RE.sub(" ", _SALES_WINDOW_RE.sub(" ", normalized))
    if extract_restock_target_days(stripped):
        return False
    return bool(_RESTOCK_TARGET_CUE_RE.search(stripped))


_SQL_HAVING_OPS: tuple[tuple[str, str], ...] = (
    (r"小于等于|不超过|不高于|至多|最多|<=|≤", "<="),
    (r"大于等于|不少于|不低于|至少|>=|≥", ">="),
    (r"低于|不足|不到|小于|<", "<"),
    (r"高于|超过|大于|>", ">"),
    (r"等于|=", "="),
)
_SQL_HAVING_RE = re.compile(
    r"("
    + "|".join(p for p, _ in _SQL_HAVING_OPS)
    + r")\s*(-?\d{1,12}(?:\.\d{1,4})?)"
)
_SQL_OP_NORM = {
    "eq": "=",
    "lt": "<",
    "lte": "<=",
    "gt": ">",
    "gte": ">=",
}
_SQL_AGG_NAMES = {"sum", "min", "max", "avg"}


def _norm_decimal_str(raw: str) -> str:
    from decimal import Decimal, InvalidOperation

    try:
        val = Decimal(raw.strip())
    except (InvalidOperation, ValueError):
        return raw.strip()
    normalized = format(val.normalize(), "f")
    return "0" if normalized == "-0" else normalized


def _having_op(token: str) -> str:
    for pattern, op in _SQL_HAVING_OPS:
        if re.fullmatch(pattern, token):
            return op
    return token


def _extract_sql_dimensions(text: str) -> frozenset[str]:
    """Extract all requested grouping dimensions, including multi-dimension lists like '按店铺和 SKU'."""
    dims = {dim for dim, pattern in _SQL_DIM_PATTERNS if pattern.search(text)}
    for match in _SQL_DIM_CLAUSE_RE.finditer(text):
        clause = match.group(1).strip()
        for part in re.split(r"\s*(?:和|与|、|及)\s*", clause):
            token = part.strip()
            if not token:
                continue
            for dim, exact_re in _SQL_DIM_EXACT_TOKENS:
                if exact_re.fullmatch(token):
                    dims.add(dim)
                    break
    return frozenset(dims)


def _extract_expected_agg(text: str, view: str | None) -> str:
    """Determine expected SQL aggregate function (default 'sum'; 'avg'/'min'/'max' only when explicit on inventory)."""
    if view == "inventory":
        if _SQL_AVG_CUE_RE.search(text):
            return "avg"
        if _SQL_MIN_CUE_RE.search(text):
            return "min"
        if _SQL_MAX_CUE_RE.search(text):
            return "max"
    return "sum"


def extract_sql_having(
    text: str,
    view: str | None,
    metrics: frozenset[str],
    *,
    agg: str = "sum",
) -> frozenset[tuple[str, str, str]]:
    """Extract normalized HAVING threshold conditions (expr_key, op, decimal_value) from natural language."""
    if not text.strip() or not view:
        return frozenset()
    clauses: list[tuple[str, str, str]] = []
    metric_patterns = _SQL_METRIC_PATTERNS.get(view, ())
    # Ordered list of metrics found by position so each threshold binds to the closest preceding metric.
    metric_hits: list[tuple[int, str]] = []
    for metric_name, pat in metric_patterns:
        for m in pat.finditer(text):
            metric_hits.append((m.start(), metric_name))
    metric_hits.sort(key=lambda item: item[0])

    for match in _SQL_HAVING_RE.finditer(text):
        op = _having_op(match.group(1))
        val_str = _norm_decimal_str(match.group(2))
        pos = match.start()
        # Pick the closest preceding metric mention; fall back to sole requested metric.
        preceding = [m_name for m_pos, m_name in metric_hits if m_pos < pos]
        target_metric: str | None = None
        if preceding:
            target_metric = preceding[-1]
        elif len(metrics) == 1:
            target_metric = next(iter(metrics))
        if target_metric:
            clauses.append((f"{agg}_{target_metric}", op, val_str))
    return frozenset(clauses)


def _extract_order_expr_from_text(
    text: str,
    view: str | None,
    metrics: frozenset[str],
    dimensions: frozenset[str],
    sort: str | None,
    limit: int | None,
    *,
    agg: str = "sum",
) -> str | None:
    """Identify the expected primary ORDER BY expression key (e.g., 'sum_quantity', 'avg_available', or 'day')."""
    if sort is None and limit is None:
        return None
    # Explicit sort-by-dimension wording (e.g., "按日期降序" / "按SKU升序").
    explicit_dim_sort = re.search(
        r"按\s*(日期|天|日|SKU|商品|仓库|店铺|站点)\s*(?:排序|降序|升序|从高到低|从低到高|倒序)",
        text,
        re.I,
    )
    if explicit_dim_sort:
        label = explicit_dim_sort.group(1).lower()
        if label in {"日期", "天", "日"}:
            return "day"
        if label in {"sku", "商品"}:
            return "sku"
        if label == "仓库":
            return "warehouse"
        if label == "店铺":
            return "store"
        if label == "站点":
            return "site"
    # Otherwise, a metric ranking ("销量前3名", "广告花费最高") MUST sort by the primary aggregate metric!
    if view and view in _SQL_METRIC_PATTERNS:
        # Prefer the metric closest to the ranking/limit expression if multiple exist.
        rank_match = _SQL_LIMIT_RE.search(text) or _SQL_ASC_RE.search(text) or _SQL_DESC_RE.search(text)
        if rank_match:
            rank_pos = rank_match.start()
            preceding: list[tuple[int, str]] = []
            for metric_name, pat in _SQL_METRIC_PATTERNS[view]:
                if metric_name not in metrics:
                    continue
                for m in pat.finditer(text):
                    if m.start() <= rank_pos:
                        preceding.append((m.start(), metric_name))
            if preceding:
                preceding.sort(key=lambda item: item[0])
                return f"{agg}_{preceding[-1][1]}"
    if len(metrics) == 1:
        return f"{agg}_{next(iter(metrics))}"
    if metrics:
        return f"{agg}_{sorted(metrics)[0]}"
    return None


def extract_sql_spec(text: str, *, view_override: str | None = None) -> dict[str, Any]:
    """Extract structured SQL intent (view, metrics, metric_aggs, dimensions, sort, limit, order_expr, having)."""
    view: str | None = view_override
    if view is None:
        for name, pattern in _SQL_VIEW_PATTERNS:
            if pattern.search(text):
                view = name
                break
    metrics: set[str] = set()
    if view and view in _SQL_METRIC_PATTERNS:
        for metric_name, pattern in _SQL_METRIC_PATTERNS[view]:
            if pattern.search(text):
                metrics.add(metric_name)
    dimensions = _extract_sql_dimensions(text)
    expected_agg = _extract_expected_agg(text, view)
    sort: str | None = None
    if _SQL_ASC_RE.search(text):
        sort = "asc"
    elif _SQL_DESC_RE.search(text):
        sort = "desc"
    limit: int | None = None
    if match := _SQL_LIMIT_RE.search(text):
        raw_limit = match.group(1) or match.group(2) or match.group(3)
        if raw_limit:
            limit = _parse_number(raw_limit)
    # Ranking phrases with Top N imply descending unless explicitly ascending ("后3名" / "最低" / "升序").
    if limit is not None and sort is None:
        sort = "desc"
    frozen_metrics = frozenset(metrics)
    frozen_metric_aggs = frozenset((expected_agg, m) for m in frozen_metrics)
    having = extract_sql_having(text, view, frozen_metrics, agg=expected_agg)
    order_expr = _extract_order_expr_from_text(
        text, view, frozen_metrics, dimensions, sort, limit, agg=expected_agg
    )
    return {
        "view": view,
        "metrics": frozen_metrics,
        "metric_aggs": frozen_metric_aggs,
        "dimensions": dimensions,
        "sort": sort,
        "limit": limit,
        "order_expr": order_expr,
        "having": having,
    }


def _sqlglot_expr_key(expr: Any, aliases: dict[str, str] | None = None) -> str | None:
    from sqlglot import exp as sg_exp

    if isinstance(expr, sg_exp.Column):
        name = expr.name.lower()
        return aliases.get(name, name) if aliases else name
    if expr.key in _SQL_AGG_NAMES and isinstance(getattr(expr, "this", None), sg_exp.Column):
        key = f"{expr.key}_{expr.this.name.lower()}"
        return aliases.get(key, key) if aliases else key
    return None


def _sqlglot_extract_having(expr: Any, aliases: dict[str, str]) -> list[tuple[str, str, str]]:
    from sqlglot import exp as sg_exp

    if isinstance(expr, sg_exp.And):
        return _sqlglot_extract_having(expr.left, aliases) + _sqlglot_extract_having(expr.right, aliases)
    op = _SQL_OP_NORM.get(expr.key)
    if not op:
        return []
    lhs = _sqlglot_expr_key(expr.left, aliases)
    rhs = expr.right
    neg = isinstance(rhs, sg_exp.Neg)
    if neg:
        rhs = rhs.this
    if lhs and isinstance(rhs, sg_exp.Literal) and not rhs.is_string:
        val_str = _norm_decimal_str(f"-{rhs.this}" if neg else str(rhs.this))
        return [(lhs, op, val_str)]
    return []


def extract_compiled_sql_spec(sql: str) -> dict[str, Any]:
    """Parse canonical compiled SQL via sqlglot AST (with alias resolution) for exact verification."""
    empty = {
        "view": None,
        "metrics": frozenset(),
        "metric_aggs": frozenset(),
        "dimensions": frozenset(),
        "order_by": (),
        "sort": None,
        "limit": None,
        "having": frozenset(),
    }
    if not sql or not sql.strip():
        return empty
    from sqlglot import exp as sg_exp, parse as sg_parse
    from sqlglot.errors import SqlglotError

    try:
        trees = sg_parse(sql, read="mysql")
    except (SqlglotError, RecursionError, ValueError):
        return empty
    if len(trees) != 1 or not isinstance(trees[0], sg_exp.Select):
        return empty
    tree = trees[0]
    source = tree.args.get("from_")
    view = source.this.name.lower() if (source and isinstance(source.this, sg_exp.Table)) else None

    aliases: dict[str, str] = {}
    metrics: set[str] = set()
    metric_aggs: set[tuple[str, str]] = set()
    for item in tree.expressions:
        unaliased = item.unalias()
        expr_key = _sqlglot_expr_key(unaliased)
        if unaliased.key in _SQL_AGG_NAMES and isinstance(getattr(unaliased, "this", None), sg_exp.Column):
            m_name = unaliased.this.name.lower()
            metrics.add(m_name)
            metric_aggs.add((unaliased.key, m_name))
        if item.alias and expr_key:
            aliases[item.alias.lower()] = expr_key

    dims: set[str] = set()
    group = tree.args.get("group")
    if group and group.expressions:
        for g in group.expressions:
            if isinstance(g, sg_exp.Column):
                dims.add(g.name.lower())

    order_by: list[tuple[str, str]] = []
    order = tree.args.get("order")
    if order and order.expressions:
        for item in order.expressions:
            key = _sqlglot_expr_key(item.this, aliases)
            direction = "desc" if item.args.get("desc") else "asc"
            if key:
                order_by.append((key, direction))
    primary_sort = order_by[0][1] if order_by else None

    limit: int | None = None
    limit_node = tree.args.get("limit")
    if limit_node is not None and isinstance(limit_node.expression, sg_exp.Literal) and not limit_node.expression.is_string:
        if str(limit_node.expression.this).isdecimal():
            limit = int(limit_node.expression.this)

    having_items: set[tuple[str, str, str]] = set()
    having = tree.args.get("having")
    if having is not None:
        having_items.update(_sqlglot_extract_having(having.this, aliases))

    return {
        "view": view,
        "metrics": frozenset(metrics),
        "metric_aggs": frozenset(metric_aggs),
        "dimensions": frozenset(dims),
        "order_by": tuple(order_by),
        "sort": primary_sort,
        "limit": limit,
        "having": frozenset(having_items),
    }


_SQL_DOMAIN_TO_VIEW: dict[str, str] = {
    "sales": "sales",
    "ads": "ads",
    "profit": "finance",
    "stock": "inventory",
}
_SQL_VIEW_MEASURES: dict[str, frozenset[str]] = {
    view.name: frozenset(view.measures) for view in (SALES, INVENTORY, ADS, FINANCE)
}


def sql_spec_from_ir(ir: Any, *, view_override: str | None = None) -> dict[str, Any]:
    """Build a structured SQL validation spec directly from an IntentIR object (no regex parsing)."""
    from decimal import Decimal

    view: str | None = view_override
    if view is None:
        domains = getattr(ir, "domains", None) or ()
        if domains:
            view = _SQL_DOMAIN_TO_VIEW.get(domains[0])
    if view == "inventory":
        raw_agg = str(getattr(ir, "agg", None) or "sum").lower()
        expected_agg = raw_agg if raw_agg in _SQL_AGG_NAMES else "sum"
    else:
        expected_agg = "sum"

    raw_metrics = [str(m).strip().lower() for m in (getattr(ir, "sql_metrics", None) or ()) if m]
    metrics = frozenset(raw_metrics)
    metric_aggs = frozenset((expected_agg, m) for m in metrics)
    dimensions = frozenset(str(d).strip().lower() for d in (getattr(ir, "group_by", None) or ()) if d)
    limit = getattr(ir, "top_n", None)
    sort = getattr(ir, "sort_dir", None)
    if limit is not None and sort is None:
        sort = "desc"
    order_expr: str | None = None
    if (sort is not None or limit is not None) and raw_metrics:
        order_expr = f"{expected_agg}_{raw_metrics[0]}"

    allowed_measures = _SQL_VIEW_MEASURES.get(view or "", frozenset())
    having_items: set[tuple[str, str, str]] = set()
    for flt in (getattr(ir, "filters", None) or ()):
        field = str(getattr(flt, "field", "") or "").strip().lower()
        op = str(getattr(flt, "op", "") or "").strip()
        value = getattr(flt, "value", None)
        if not field or field not in allowed_measures or op not in {"<", "<=", ">", ">=", "=", "!="}:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
            continue
        having_items.add((f"{expected_agg}_{field}", op, _norm_decimal_str(str(value))))

    allow_limit_one = bool(getattr(ir, "singular_extreme", False) and limit is None)
    return {
        "view": view,
        "metrics": metrics,
        "metric_aggs": metric_aggs,
        "dimensions": dimensions,
        "sort": sort,
        "limit": limit,
        "order_expr": order_expr,
        "having": frozenset(having_items),
        "allow_limit_one": allow_limit_one,
    }


def _is_singular_extreme_query(text: str) -> bool:
    """Return True for singular extreme questions (e.g. '哪个店铺贡献利润最高？', '可用库存最低的仓库')."""
    return bool(text and _SQL_SINGULAR_EXTREME_RE.search(text))


def validate_sql_against_goal(
    question: str,
    canonical_sql: str,
    *,
    view_name: str | None = None,
    goal: BusinessGoal | None = None,
    ir: Any | None = None,
) -> tuple[bool, list[str]]:
    """Strictly verify compiled SQL against structured user intent.

    When ``ir`` is provided (and ``goal`` is None), validates directly against
    ``sql_spec_from_ir(ir, view_override=view_name)`` without regex re-parsing.
    Rejects both missing required clauses and unauthorized model-added constraints
    (extra unrequested grouping dimensions other than server-enforced view partitions,
    extra unrequested LIMIT truncation except LIMIT 1 on singular extreme questions,
    extra unrequested HAVING filters, and wrong aggregate functions such as
    AVG/MIN/MAX when SUM is requested).
    """
    if goal is not None:
        req_view = goal.sql_view
        req_metrics = goal.sql_metrics
        req_metric_aggs = goal.sql_metric_aggs
        req_dims = goal.sql_dimensions
        req_sort = goal.sql_sort
        req_limit = goal.sql_limit
        req_order_expr = goal.sql_order_expr
        req_having = goal.sql_having
        allow_limit_one = _is_singular_extreme_query(goal.source_clause or question)
    elif ir is not None:
        spec = sql_spec_from_ir(ir, view_override=view_name)
        req_view = spec["view"]
        req_metrics = spec["metrics"]
        req_metric_aggs = spec["metric_aggs"]
        req_dims = spec["dimensions"]
        req_sort = spec["sort"]
        req_limit = spec["limit"]
        req_order_expr = spec["order_expr"]
        req_having = spec["having"]
        allow_limit_one = bool(spec["allow_limit_one"])
    else:
        spec = extract_sql_spec(question, view_override=view_name)
        req_view = spec["view"]
        req_metrics = spec["metrics"]
        req_metric_aggs = spec["metric_aggs"]
        req_dims = spec["dimensions"]
        req_sort = spec["sort"]
        req_limit = spec["limit"]
        req_order_expr = spec["order_expr"]
        req_having = spec["having"]
        allow_limit_one = _is_singular_extreme_query(question)

    compiled = extract_compiled_sql_spec(canonical_sql)
    reasons: list[str] = []

    if req_view is not None and compiled["view"] != req_view:
        reasons.append(f"数据集应为 {req_view}，实际为 {compiled['view'] or '未知'}")
    if req_metrics and not (req_metrics <= compiled["metrics"]):
        missing_m = sorted(req_metrics - compiled["metrics"])
        reasons.append("缺少指标：" + "、".join(_SQL_METRIC_LABELS.get(m, m) for m in missing_m))
    if req_metric_aggs and not (req_metric_aggs <= compiled["metric_aggs"]):
        missing_aggs = sorted(req_metric_aggs - compiled["metric_aggs"])
        reasons.append("聚合方式不匹配：" + "、".join(f"{agg.upper()}({m})" for agg, m in missing_aggs))
    if req_dims and not (req_dims <= compiled["dimensions"]):
        missing_d = sorted(req_dims - compiled["dimensions"])
        reasons.append("缺少分组维度：" + "、".join(_SQL_DIM_LABELS.get(d, d) for d in missing_d))
    # Reject extra unrequested grouping dimensions while preserving server-mandated partition columns.
    effective_view = req_view or compiled["view"]
    allowed_required_dims = _SQL_VIEW_REQUIRED_DIMS.get(effective_view or "", frozenset())
    extra_dims = compiled["dimensions"] - req_dims - allowed_required_dims
    if extra_dims:
        reasons.append("包含未要求的分组维度：" + "、".join(_SQL_DIM_LABELS.get(d, d) for d in sorted(extra_dims)))
    if req_sort is not None or req_order_expr is not None or req_limit is not None:
        if not compiled["order_by"]:
            reasons.append("缺少要求的排序条件")
        else:
            actual_expr, actual_dir = compiled["order_by"][0]
            if req_sort is not None and actual_dir != req_sort:
                reasons.append(
                    f"排序方向应为 {'降序' if req_sort == 'desc' else '升序'}，实际为 {'降序' if actual_dir == 'desc' else '升序'}"
                )
            if req_order_expr is not None and actual_expr != req_order_expr:
                reasons.append(f"排序依据应为 {req_order_expr}，实际为 {actual_expr}")
    if req_limit is not None:
        if compiled["limit"] != req_limit:
            reasons.append(
                f"条数限制应为前 {req_limit} 名，实际为 {compiled['limit'] if compiled['limit'] is not None else '未限制'}"
            )
    elif compiled["limit"] is not None:
        if not (allow_limit_one and compiled["limit"] == 1):
            reasons.append(f"未要求条数限制，不应擅自限制为前 {compiled['limit']} 条")
    if req_having != compiled["having"]:
        missing_h = sorted(req_having - compiled["having"])
        extra_h = sorted(compiled["having"] - req_having)
        if missing_h:
            reasons.append("筛选阈值不匹配：" + "、".join(f"{e} {op} {v}" for e, op, v in missing_h))
        if extra_h:
            reasons.append("包含未要求的筛选条件：" + "、".join(f"{e} {op} {v}" for e, op, v in extra_h))
    return (not reasons), reasons


def extract_stock_metric(text: str) -> str | None:
    """Identify the explicit stock metric requested in a single stock clause."""
    if not text.strip():
        return None
    if STOCK_AGE.search(text) or "库龄" in text:
        return "average_age"
    if "在途" in text:
        return "inbound"
    if re.search(r"覆盖(?:天数)?|可售天数|够卖|能卖|能撑|还能卖|多少天|几天|多久", text):
        return "coverage_days"
    if PURE_STOCK.search(text):
        return "available"
    return None


def extract_filters(text: str) -> frozenset[str]:
    return frozenset(tag for marker, tag in _FILTER_MARKERS if marker in text)


def direct_tool_match(tool: str, text: str) -> bool:
    """Verify that `tool` directly satisfies the business goal of `text` (no diagnostic fallback)."""
    if not text.strip() or intent.WRITE.search(text):
        return False
    if tool in TOOLS:
        if tool == "orders" and re.search(r"(?<!采购)订单", text):
            return True
        anchor = intent.ANCHORS.get(tool)
        return bool(TOOLS[tool].pattern.search(text) or (anchor and re.search(anchor, text)))
    if tool == "sql":
        return nl2sql.requested(text, {})
    if tool == "stock":
        if SIGNALS["restock"].search(text) and not PURE_STOCK.search(text):
            return False
        return bool(STOCK.search(text))
    return bool(tool in SIGNALS and SIGNALS[tool].search(text))


def clause_domains(text: str) -> dict[str, str]:
    """Identify explicit business domains present in a single clause using registered patterns."""
    found: dict[str, str] = {}
    if not text.strip():
        return found
    # Strip lookback sales denominator phrases (e.g. "按近14天销量计算的库存覆盖" or
    # "按近14天销量，测算补货") so "销量" is not misclassified as an independent sales goal.
    cleaned = _SALES_BASIS_PHRASE_RE.sub("", text)
    # Strip replenishment target coverage phrases (e.g. "目标覆盖天数为14天", "补到能卖14天")
    # before matching PURE_STOCK so "覆盖"/"能卖" inside a restock target never creates a phantom stock goal.
    cleaned_for_stock = _RESTOCK_TARGET_PHRASE_RE.sub("", cleaned)
    matchers = {
        "stock": lambda s: bool(PURE_STOCK.search(cleaned_for_stock)),
        "sales": lambda s: bool(PURE_SALES.search(s)),
        "restock": lambda s: bool(SIGNALS["restock"].search(s)),
        "todos": lambda s: bool(SIGNALS["todos"].search(s)),
        "quotes": lambda s: "供应商报价" in s or bool(TOOLS["quotes"].pattern.search(s)),
        "orders": lambda s: "待发货订单" in s or bool(TOOLS["orders"].pattern.search(s)),
        "rate": lambda s: bool(TOOLS["rate"].pattern.search(s)),
        "ads": lambda s: bool(SIGNALS["ads"].search(s)),
        "profit": lambda s: bool(SIGNALS["profit"].search(s)),
        "returns": lambda s: bool(SIGNALS["returns"].search(s)),
        "logistics": lambda s: bool(PURE_LOGISTICS.search(s)),
        "policy": lambda s: bool(GUIDANCE.search(s)),
        "brief": lambda s: bool(PURE_BRIEF.search(s)),
    }
    for key, label in _DOMAIN_LABELS:
        if matchers[key](cleaned):
            found[key] = label
    for key, spec in TOOLS.items():
        if key not in found and spec.pattern.search(cleaned):
            found[key] = spec.title
    return found


def benign_residual(clause: str, quotes: list[str]) -> bool:
    """Return True only when removing verbatim quotes leaves nothing beyond wrapper verbs/punctuation."""
    remainder = clause
    for quote in quotes:
        remainder = remainder.replace(quote, " ", 1)
    cleaned = BENIGN_WRAPPER.sub("", remainder).strip()
    return not cleaned


def _goal_label(
    domain: str,
    *,
    skus: frozenset[str] = frozenset(),
    stores: frozenset[str] = frozenset(),
    warehouses: frozenset[str] = frozenset(),
    sales_window_days: int | None = None,
    target_cover_days: int | None = None,
    metric: str | None = None,
    sql_view: str | None = None,
    sql_metrics: frozenset[str] = frozenset(),
    sql_dimensions: frozenset[str] = frozenset(),
    sql_sort: str | None = None,
    sql_limit: int | None = None,
    sql_having: frozenset[tuple[str, str, str]] = frozenset(),
) -> str:
    if domain == "sql":
        parts: list[str] = []
        if len(stores) == 1:
            sid = next(iter(stores))
            parts.append(_STORE_LABELS.get(sid, sid))
        if len(warehouses) == 1:
            wid = next(iter(warehouses))
            parts.append(_WAREHOUSE_LABELS.get(wid, wid))
        if len(skus) == 1:
            parts.append(next(iter(skus)))
        if sales_window_days is not None:
            parts.append(f"近{sales_window_days}天")
        if sql_dimensions:
            dim_text = "、".join(_SQL_DIM_LABELS.get(d, d) for d in sorted(sql_dimensions))
            parts.append(f"按{dim_text}汇总")
        if sql_metrics:
            metric_text = "、".join(_SQL_METRIC_LABELS.get(m, m) for m in sorted(sql_metrics))
            parts.append(metric_text)
        elif sql_view:
            parts.append({"sales": "销售统计", "ads": "广告统计", "inventory": "库存统计", "finance": "财务统计"}.get(sql_view, "统计查询"))
        else:
            parts.append("SQL统计")
        if sql_having:
            having_parts: list[str] = []
            for expr_key, op, val in sorted(sql_having):
                _, _, metric_name = expr_key.partition("_")
                if len(sql_metrics) == 1 and metric_name in sql_metrics:
                    having_parts.append(f"{op}{val}")
                else:
                    metric_label = _SQL_METRIC_LABELS.get(metric_name, expr_key)
                    having_parts.append(f"{metric_label}{op}{val}")
            parts.append("（" + "且".join(having_parts) + "）")
        if sql_limit is not None:
            rank_prefix = "后" if sql_sort == "asc" else "前"
            parts.append(f"（{rank_prefix}{sql_limit}名）")
        elif sql_sort == "asc":
            parts.append("（升序）")
        return "".join(parts)
    base = _DOMAIN_LABEL_MAP.get(domain) or (TOOLS[domain].title if domain in TOOLS else domain)
    if domain == "stock" and metric == "inbound":
        base = "在途库存"
    elif domain == "stock" and metric == "average_age":
        base = "平均库龄"
    elif domain == "stock" and metric == "coverage_days":
        base = "库存覆盖"
    parts = []
    if len(stores) == 1:
        sid = next(iter(stores))
        parts.append(_STORE_LABELS.get(sid, sid))
    if len(warehouses) == 1:
        wid = next(iter(warehouses))
        parts.append(_WAREHOUSE_LABELS.get(wid, wid))
    if len(skus) == 1:
        parts.append(next(iter(skus)))
    if sales_window_days is not None and domain in {"sales", "ads", "profit", "stock"}:
        parts.append(f"近{sales_window_days}天")
    if target_cover_days is not None and domain == "restock":
        parts.append(f"{target_cover_days}天")
    parts.append(base)
    return "".join(parts) if len(parts) <= 2 else " ".join(parts)


def _split_clause_segments(clause: str) -> list[str]:
    """Split a clause into sub-segments when coordinating connectors separate distinct goals."""
    major = [seg.strip() for seg in _MAJOR_SPLIT.split(clause) if seg.strip()]
    segments: list[str] = []
    for seg in major:
        # Keep SQL grouping expressions like "按店铺和SKU汇总销量" intact,
        # but split genuinely distinct coordinated SQL queries.
        if nl2sql.requested(seg, {}):
            subparts = [part.strip() for part in _COORD_SPLIT.split(seg) if part.strip()]
            if len(subparts) > 1 and all(nl2sql.requested(part, {}) for part in subparts):
                segments.extend(subparts)
            else:
                segments.append(seg)
            continue
        subparts = [part.strip() for part in _COORD_SPLIT.split(seg) if part.strip()]
        if len(subparts) > 1 and all(clause_domains(part) for part in subparts):
            segments.extend(subparts)
        else:
            segments.append(seg)
    return segments


def isolate_task_clause(clause: str, quote: str, tool: str) -> str:
    """Return the sub-clause owning `quote` inside `clause` without sibling-goal spillover.

    Preserves BOTH leading basis/modifier chunks (e.g., "按近14天销量，测算补货")
    AND trailing modifier chunks (e.g., "测算补货，补到能卖14天" / "测算补货，目标是两周")
    when the model quotes only "测算补货", while isolating independent sibling goals
    (e.g., "查近14天销量并测算补货" -> sales="查近14天销量", restock="测算补货").
    """
    if not clause.strip():
        return quote
    segments = _split_clause_segments(clause)
    matched = next((seg for seg in segments if quote and quote in seg), None)
    if matched is None:
        return quote or clause
    comma_parts = [part.strip() for part in re.split(r"[，,]", matched) if part.strip()]
    if len(comma_parts) > 1:
        idx = next((i for i, part in enumerate(comma_parts) if quote in part), None)
        if idx is not None:
            leading: list[str] = []
            for prev in reversed(comma_parts[:idx]):
                prev_domains = clause_domains(prev)
                is_basis = bool(_SALES_BASIS_CHUNK_RE.match(prev))
                if is_basis or not prev_domains or (tool == "restock" and set(prev_domains) == {"restock"}):
                    leading.append(prev)
                else:
                    break
            leading.reverse()
            trailing: list[str] = []
            for extra in comma_parts[idx + 1 :]:
                extra_domains = clause_domains(extra)
                if not extra_domains or (tool == "restock" and set(extra_domains) == {"restock"}):
                    trailing.append(extra)
                else:
                    break
            return "，".join([*leading, comma_parts[idx], *trailing])
    return matched


def _expand_segment_goals(segment: str, branch: GoalBranch) -> list[BusinessGoal]:
    """Expand one segment into atomic BusinessGoal objects across domains, windows, and scopes."""
    is_sql = nl2sql.requested(segment, {})
    domains = clause_domains(segment)
    if is_sql:
        skus = frozenset(sku_codes(segment))
        stores = frozenset(requested_stores(segment, None))
        warehouses = frozenset(warehouse_ids(segment))
        windows = extract_sales_windows(segment)
        window = windows[0] if len(windows) == 1 else None
        spec = extract_sql_spec(segment)
        return [
            BusinessGoal(
                branch=branch,
                domain="sql",
                label=_goal_label(
                    "sql",
                    skus=skus,
                    stores=stores,
                    warehouses=warehouses,
                    sales_window_days=window,
                    sql_view=spec["view"],
                    sql_metrics=spec["metrics"],
                    sql_dimensions=spec["dimensions"],
                    sql_sort=spec["sort"],
                    sql_limit=spec["limit"],
                    sql_having=spec["having"],
                ),
                sku_codes=skus,
                store_ids=stores,
                warehouse_ids=warehouses,
                sales_window_days=window,
                filters=extract_filters(segment),
                grouping_or_ranking="sql",
                sql_view=spec["view"],
                sql_metrics=spec["metrics"],
                sql_metric_aggs=spec["metric_aggs"],
                sql_dimensions=spec["dimensions"],
                sql_sort=spec["sort"],
                sql_limit=spec["limit"],
                sql_order_expr=spec["order_expr"],
                sql_having=spec["having"],
                source_clause=segment,
            )
        ]
    if not domains:
        return []

    skus = frozenset(sku_codes(segment))
    stores = frozenset(requested_stores(segment, None))
    warehouses = frozenset(warehouse_ids(segment))
    sales_windows = extract_sales_windows(segment)
    restock_targets = extract_restock_target_days(segment)
    filters = extract_filters(segment)

    goals: list[BusinessGoal] = []
    for domain in domains:
        metric = extract_stock_metric(segment) if domain == "stock" else None
        domain_windows = list(sales_windows)
        if domain == "stock":
            # Align stock coverage window parsing with Window B's authoritative parse_stock_window.
            basis = parse_stock_window(segment)
            if basis["status"] == "resolved" and basis["sales_window_days"] is not None:
                domain_windows = [basis["sales_window_days"]]
                metric = "coverage_days"
        # Expand multiple windows within the same domain (e.g. "查近7天和近14天销量").
        if domain in {"sales", "ads", "profit", "stock"} and len(domain_windows) > 1:
            for win in domain_windows:
                goals.append(
                    BusinessGoal(
                        branch=branch,
                        domain=domain,
                        label=_goal_label(domain, skus=skus, stores=stores, warehouses=warehouses, sales_window_days=win, metric=metric),
                        sku_codes=skus,
                        store_ids=stores,
                        warehouse_ids=warehouses,
                        sales_window_days=win,
                        metric=metric,
                        filters=filters,
                        source_clause=segment,
                    )
                )
            continue

        # Expand multiple restock targets if present.
        if domain == "restock" and len(restock_targets) > 1:
            for tgt in restock_targets:
                goals.append(
                    BusinessGoal(
                        branch=branch,
                        domain=domain,
                        label=_goal_label(domain, skus=skus, stores=stores, warehouses=warehouses, target_cover_days=tgt),
                        sku_codes=skus,
                        store_ids=stores,
                        warehouse_ids=warehouses,
                        target_cover_days=tgt,
                        filters=filters,
                        source_clause=segment,
                    )
                )
            continue

        win = domain_windows[0] if (len(domain_windows) == 1 and domain in {"sales", "ads", "profit", "stock"}) else None
        tgt = restock_targets[0] if (len(restock_targets) == 1 and domain == "restock") else None

        # Expand multiple explicit SKUs / warehouses / stores when clearly enumerating distinct targets
        # (only when there is one domain in this segment and no group-rank reference).
        if len(domains) == 1 and not RANK.search(segment):
            if len(skus) > 1 and len(stores) <= 1 and len(warehouses) <= 1:
                for code in sorted(skus):
                    goals.append(
                        BusinessGoal(
                            branch=branch,
                            domain=domain,
                            label=_goal_label(
                                domain, skus=frozenset({code}), stores=stores, warehouses=warehouses,
                                sales_window_days=win, target_cover_days=tgt, metric=metric,
                            ),
                            sku_codes=frozenset({code}),
                            store_ids=stores,
                            warehouse_ids=warehouses,
                            sales_window_days=win,
                            target_cover_days=tgt,
                            metric=metric,
                            filters=filters,
                            source_clause=segment,
                        )
                    )
                continue
            if len(warehouses) > 1 and domain in {"stock", "restock", "logistics", "inspection"} and len(skus) <= 1:
                for wid in sorted(warehouses):
                    goals.append(
                        BusinessGoal(
                            branch=branch,
                            domain=domain,
                            label=_goal_label(
                                domain, skus=skus, stores=stores, warehouses=frozenset({wid}),
                                sales_window_days=win, target_cover_days=tgt, metric=metric,
                            ),
                            sku_codes=skus,
                            store_ids=stores,
                            warehouse_ids=frozenset({wid}),
                            sales_window_days=win,
                            target_cover_days=tgt,
                            metric=metric,
                            filters=filters,
                            source_clause=segment,
                        )
                    )
                continue
            if len(stores) > 1 and domain in {"sales", "ads", "profit"} and len(skus) <= 1:
                for sid in sorted(stores):
                    goals.append(
                        BusinessGoal(
                            branch=branch,
                            domain=domain,
                            label=_goal_label(
                                domain, skus=skus, stores=frozenset({sid}), warehouses=warehouses,
                                sales_window_days=win, target_cover_days=tgt, metric=metric,
                            ),
                            sku_codes=skus,
                            store_ids=frozenset({sid}),
                            warehouse_ids=warehouses,
                            sales_window_days=win,
                            target_cover_days=tgt,
                            metric=metric,
                            filters=filters,
                            source_clause=segment,
                        )
                    )
                continue

        goals.append(
            BusinessGoal(
                branch=branch,
                domain=domain,
                label=_goal_label(
                    domain, skus=skus, stores=stores, warehouses=warehouses,
                    sales_window_days=win, target_cover_days=tgt, metric=metric,
                ),
                sku_codes=skus,
                store_ids=stores,
                warehouse_ids=warehouses,
                sales_window_days=win,
                target_cover_days=tgt,
                metric=metric,
                filters=filters,
                source_clause=segment,
            )
        )
    return goals


def extract_clause_goals(clause: str, *, branch: GoalBranch) -> list[BusinessGoal]:
    """Extract structured atomic BusinessGoal items from a single clause."""
    if not clause.strip():
        return []
    goals: list[BusinessGoal] = []
    for segment in _split_clause_segments(clause):
        goals.extend(_expand_segment_goals(segment, branch))
    # Deduplicate structurally identical goals while preserving order.
    unique: list[BusinessGoal] = []
    seen: set[tuple[Any, ...]] = set()
    for goal in goals:
        sql_identity = (
            (
                goal.sql_view,
                goal.sql_metrics,
                goal.sql_metric_aggs,
                goal.sql_dimensions,
                goal.sql_sort,
                goal.sql_limit,
                goal.sql_order_expr,
                goal.sql_having,
            )
            if (goal.domain == "sql" and (goal.sql_view or goal.sql_metrics))
            else (re.sub(r"\s+", "", goal.source_clause) if goal.domain == "sql" else None)
        )
        key = (
            goal.branch, goal.domain, goal.sku_codes, goal.store_ids, goal.warehouse_ids,
            goal.sales_window_days, goal.target_cover_days, goal.metric, goal.filters,
            goal.grouping_or_ranking, sql_identity,
        )
        if key not in seen:
            seen.add(key)
            unique.append(goal)
    return unique


def extract_plan_goals(question: str, condition: Any | None) -> list[BusinessGoal]:
    """Extract all structured BusinessGoal items across a plain or conditional question."""
    if not condition:
        return extract_clause_goals(question, branch="main")
    goals: list[BusinessGoal] = []
    goals.extend(extract_clause_goals(condition.scope, branch="scope"))
    goals.extend(extract_clause_goals(condition.yes, branch="yes"))
    if condition.no:
        goals.extend(extract_clause_goals(condition.no, branch="no"))
    return goals


def _task_branch(plan: Any, task_id: int) -> GoalBranch:
    if not plan.condition:
        return "main"
    if task_id in plan.branches:
        return "yes" if plan.branches[task_id] else "no"
    return "scope"


def task_matches_goal(
    task: Any,
    goal: BusinessGoal,
    *,
    task_branch: GoalBranch,
    bound_args: dict[str, Any] | None = None,
    resolved_sku: str | None = None,
    output: Any | None = None,
) -> bool:
    """Verify whether `task` (and its bound args / SQL output, if executed) truly satisfies `goal`."""
    if task_branch != goal.branch:
        return False

    # 1. Tool-to-domain direct semantic match (never accept diagnostic fallback like sales for restock).
    if goal.domain == "sql":
        has_output_sql = bool(
            output is not None
            and getattr(output, "sql_result", None) is not None
            and getattr(output.sql_result, "sql", None)
        )
        executed_via_nl2sql = bool(
            has_output_sql and getattr(output, "route", None) == "nl2sql"
        )
        if executed_via_nl2sql:
            # Accept verified NL2SQL execution evidence even when the planner tagged the
            # subtask with a domain tool name (e.g. ads/sales/inventory/profit).
            ok, _ = validate_sql_against_goal(task.quote, output.sql_result.sql, goal=goal)
            if not ok:
                return False
        else:
            if task.tool != "sql" or not direct_tool_match("sql", task.quote):
                return False
            if has_output_sql:
                ok, _ = validate_sql_against_goal(task.quote, output.sql_result.sql, goal=goal)
                if not ok:
                    return False
            else:
                quote_sql = extract_sql_spec(task.quote)
                if goal.sql_view is not None and quote_sql["view"] != goal.sql_view:
                    return False
                if goal.sql_metrics and not (goal.sql_metrics <= quote_sql["metrics"]):
                    return False
                if goal.sql_metric_aggs and not (goal.sql_metric_aggs <= quote_sql["metric_aggs"]):
                    return False
                if goal.sql_dimensions and not (goal.sql_dimensions <= quote_sql["dimensions"]):
                    return False
                if goal.sql_sort is not None and quote_sql["sort"] != goal.sql_sort:
                    return False
                if goal.sql_limit is not None and quote_sql["limit"] != goal.sql_limit:
                    return False
                if goal.sql_order_expr is not None and quote_sql["order_expr"] != goal.sql_order_expr:
                    return False
                if goal.sql_having and not (goal.sql_having <= quote_sql["having"]):
                    return False
        if not goal.sql_view and not goal.sql_metrics and goal.source_clause:
            if re.sub(r"\s+", "", goal.source_clause) != re.sub(r"\s+", "", task.quote):
                return False
    else:
        grouped_rank_stock = task.tool == "stock" and bool(task.source) and bool(RANK.fullmatch(task.quote))
        if task.tool == "sql":
            # A SQL task can satisfy a domain only when its quote explicitly covers that domain via SQL.
            if not (direct_tool_match("sql", task.quote) and goal.domain in clause_domains(task.quote)):
                return False
        elif task.tool != goal.domain:
            return False
        elif not (grouped_rank_stock or direct_tool_match(task.tool, task.quote)):
            return False

    # 2. Scope dimensions: SKU, store, warehouse (check both quote and bound execution args when present).
    quote_skus = sku_codes(task.quote)
    task_skus = set(quote_skus)
    if resolved_sku:
        task_skus.add(resolved_sku)
    if bound_args and bound_args.get("sku_code"):
        task_skus.update(sku_codes(str(bound_args["sku_code"])))
    if goal.sku_codes and not (goal.sku_codes <= task_skus):
        # Allow a task with no explicit SKU in quote only if it has not yet been bound AND inherits via source/scope.
        if bound_args is not None or quote_skus:
            return False

    quote_stores = requested_stores(task.quote, None)
    task_stores = set(quote_stores)
    if bound_args and bound_args.get("store_id"):
        task_stores.add(str(bound_args["store_id"]))
    if goal.store_ids and not (goal.store_ids <= task_stores):
        if quote_stores or (
            bound_args is not None
            and (bound_args.get("store_id") or goal.domain in {"sales", "ads", "profit", "sql"})
        ):
            return False

    quote_whs = warehouse_ids(task.quote)
    task_whs = set(quote_whs)
    if bound_args and bound_args.get("warehouse_id"):
        task_whs.add(str(bound_args["warehouse_id"]))
    if goal.warehouse_ids and not (goal.warehouse_ids <= task_whs):
        if bound_args is not None or quote_whs:
            return False

    # 3. Time window: distinct sales windows (e.g. 7d vs 14d) never satisfy each other!
    if goal.sales_window_days is not None:
        quote_windows = extract_sales_windows(task.quote)
        if goal.domain == "stock" and not quote_windows:
            q_basis = parse_stock_window(task.quote)
            if q_basis["status"] == "resolved" and q_basis["sales_window_days"] is not None:
                quote_windows = [q_basis["sales_window_days"]]
        bound_window = bound_args.get("sales_window_days") if bound_args is not None else None
        if bound_args is not None:
            # Once bound, the ACTUAL bound argument (or explicit question window) must match.
            effective_windows = [bound_window] if bound_window is not None else extract_sales_windows(
                str(bound_args.get("question") or "")
            )
            if goal.sales_window_days not in effective_windows:
                return False
        else:
            if goal.sales_window_days not in quote_windows:
                return False

    # 4. Restock target cover days: distinct targets never satisfy each other!
    if goal.target_cover_days is not None:
        quote_targets = extract_restock_target_days(task.quote)
        if bound_args is not None:
            bound_target = bound_args.get("target_cover_days")
            effective_targets = [bound_target] if bound_target is not None else extract_restock_target_days(
                str(bound_args.get("question") or "")
            )
            if goal.target_cover_days not in effective_targets:
                return False
        else:
            if goal.target_cover_days not in quote_targets:
                return False

    # 5. Distinct stock metrics (e.g. inbound vs average_age vs coverage_days) when explicitly stated.
    if goal.metric is not None and goal.metric != "available":
        quote_metric = extract_stock_metric(task.quote)
        bound_metric = None
        if bound_args is not None and bound_args.get("_stock_metric") is not None:
            raw_m = bound_args["_stock_metric"]
            bound_metric = raw_m.value if hasattr(raw_m, "value") else str(raw_m)
        if bound_metric is not None and bound_metric != goal.metric:
            return False
        if bound_metric is None and quote_metric is not None and quote_metric != goal.metric:
            return False

    # 6. Explicit filter markers (e.g., 待检 / 次品 / 预留 / 延误).
    if goal.filters:
        quote_filters = extract_filters(task.quote)
        if not (goal.filters <= quote_filters):
            return False

    return True


def _is_valid_empty_sql_result(out: Any | None) -> bool:
    """Return True when a validated NL2SQL query executed cleanly and legitimately matched 0 rows."""
    if out is None or getattr(out, "route", None) != "nl2sql":
        return False
    sql_result = getattr(out, "sql_result", None)
    if sql_result is None or not getattr(sql_result, "sql", None):
        return False
    if getattr(out, "missing_items", None):
        return False
    rows = getattr(sql_result, "rows", None)
    if rows is None or len(rows) > 0:
        return False
    limitations = [str(n) for n in (getattr(out, "limitations", None) or ())]
    if any(
        (
            "时间预算" in note
            or "执行预算" in note
            or "未完成" in note
            or "语义校验未通过" in note
            or ("超过" in note and "行" in note)
        )
        for note in limitations
    ):
        return False
    trace = getattr(out, "graph_trace", None) or ()
    if any(
        getattr(step, "node", None) == "budget_guard"
        or getattr(step, "status", None) in {"timeout", "fallback"}
        for step in trace
    ):
        return False
    return True


def evaluate_plan_goals(
    plan: Any,
    *,
    include_all_branches: bool = False,
    require_completed: bool = False,
) -> list[GoalEvaluation]:
    """Evaluate every structured BusinessGoal against the plan's tasks and execution outcomes."""
    goals = extract_plan_goals(plan.question, plan.condition)
    if not goals:
        return []

    matched_condition: bool | None = None
    if plan.condition:
        gates = {t.gate for t in plan.tasks.values() if t.gate}
        stock_id = next(iter(gates)) if len(gates) == 1 else None
        if stock_id and stock_id in plan.progress and plan.progress[stock_id].condition is not None:
            matched_condition = plan.progress[stock_id].condition.matched

    bound_args_map: dict[int, dict[str, Any]] = getattr(plan, "bound_args", {})
    evaluations: list[GoalEvaluation] = []

    for goal in goals:
        if not include_all_branches and plan.condition:
            if goal.branch == "yes" and matched_condition is False:
                evaluations.append(GoalEvaluation(goal=goal, status="not_triggered", note="条件不成立，未触发此分支"))
                continue
            if goal.branch == "no" and matched_condition is True:
                evaluations.append(GoalEvaluation(goal=goal, status="not_triggered", note="条件成立，未触发否则分支"))
                continue

        candidates = [
            (tid, task)
            for tid, task in plan.tasks.items()
            if task_matches_goal(
                task,
                goal,
                task_branch=_task_branch(plan, tid),
                bound_args=bound_args_map.get(tid),
                resolved_sku=plan.codes.get(tid),
                output=plan.outputs.get(tid),
            )
        ]
        if not candidates:
            evaluations.append(GoalEvaluation(goal=goal, status="missing", note=f"缺少目标：{goal.label}"))
            continue

        if not require_completed:
            evaluations.append(GoalEvaluation(goal=goal, status="completed", task_id=candidates[0][0]))
            continue

        # Final completion evaluation inspects real step status and missing_items.
        best: GoalEvaluation | None = None
        for tid, _ in candidates:
            step = plan.progress.get(tid)
            out = plan.outputs.get(tid)
            status = step.status if step else "pending"
            if (status == "answered" and (out is None or not out.missing_items)) or (
                goal.domain == "sql" and status == "partial" and _is_valid_empty_sql_result(out)
            ):
                note = "已执行合法查询，当前无匹配结果" if status == "partial" else ""
                best = GoalEvaluation(goal=goal, status="completed", task_id=tid, note=note)
                break
            if status == "skipped" and plan.condition and goal.branch in {"yes", "no"} and matched_condition is not None:
                best = GoalEvaluation(goal=goal, status="not_triggered", task_id=tid, note=step.note if step else "")
                break
            if status == "partial" or (status == "answered" and out is not None and out.missing_items):
                best = GoalEvaluation(goal=goal, status="partial_evidence", task_id=tid, note=step.note if step else "")
            elif status in {"blocked", "clarify", "refused", "timeout", "error"}:
                best = best or GoalEvaluation(goal=goal, status="failed_or_blocked", task_id=tid, note=step.note if step else "")
            else:
                best = best or GoalEvaluation(goal=goal, status="missing", task_id=tid, note="任务尚未执行")
        evaluations.append(best or GoalEvaluation(goal=goal, status="missing", note=f"缺少目标：{goal.label}"))

    return evaluations
