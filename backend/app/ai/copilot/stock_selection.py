"""Apply the same predicate to fresh, authorized warehouse rows in both chat paths."""
from dataclasses import dataclass
import re

from .conditions import ATOM, parse_expression
from .planning import LOW_COVER, SELLING_OUT, STOCK_RISK


WHICH = re.compile(r"哪些|哪几|哪个|哪款|有没有|只看|只列|只要|仅看|筛选|筛出|列出|找出|谁|几款|多少款")
REVIEW = re.compile(rf"补充|补货|要补|需补|备货|断货|缺货|不够卖|库存不足|{SELLING_OUT.pattern}")
SLOW = re.compile("滞销|卖不动|堆仓|积压")


@dataclass
class Selection:
    rows: list
    heading: str
    notes: list[str]
    partial: bool


def _predicate(q):
    text = re.sub(r"\s+", "", q)
    # An explicit request for the whole table with annotations keeps the overview.
    if re.search("标注|标出|并注明", text):
        return None
    if re.search("赶上|来得及|衔接|赶得上|断货前|售罄前", text) and not WHICH.search(text):
        return None
    if SLOW.search(text):
        return "平均库龄至少 90 天或覆盖至少 120 天", lambda r: r.get("risk_tag") == "slow_moving_aging", False
    if WHICH.search(text) and (not LOW_COVER.search(text) or len(list(ATOM.finditer(text))) > 1):
        normalized = re.sub(r"(?:可售库存|可用库存|库存|现货|可售)?(?:撑|卖|维持)不到(?=[\d一二三四五六七八九十]+天)", "覆盖不足", text)
        normalized = re.sub(r"(?:可售|库存|可用库存)(?=(?:不足|不到|低于|少于|超过|大于|[<>])[\d一二三四五六七八九十]+天)", "覆盖", normalized)
        normalized = re.sub(r"(?:近|最近|过去)\d+天", "", normalized)
        if match := ATOM.search(normalized):
            if match["unit"] or any(match[k] for k in ("available", "cover_days", "inbound", "avg_age_days")):
                expr = normalized[match.start():match.end()]
                rest = list(ATOM.finditer(normalized, match.end()))
                if rest:
                    expr = normalized[match.start():rest[-1].end()]
                parsed = parse_expression(expr)
                if "daily_sales_7d" in parsed.fields:
                    raise ValueError("日均销量筛选请使用销量报表。")
                return expr, lambda r: parsed.evaluate(r)[0], "cover_days" in parsed.fields
    if STOCK_RISK.search(text) or (REVIEW.search(text) and (WHICH.search(text) or re.search("需要补货的|需要补充的", text))):
        if re.search(r"没有断货风险|无断货风险|不会断货|不需要补货|无需补货", text):
            return "现货覆盖至少 7 天", lambda r: r["cover_days"] >= 7, True
        return "现货覆盖不足 7 天", lambda r: r["cover_days"] < 7, True
    if WHICH.search(text):
        for label, field in (("待检", "inspection_hold"), ("次品", "damaged"), ("预留", "reserved")):
            if label in text:
                zero = bool(re.search("没有|为零|为0", text))
                return label + ("量为零" if zero else "量大于零"), lambda r: (
                    (r[field] == 0 if zero else r[field] > 0) if r.get(field) is not None else None), False
        if re.search(r"没有在途|无在途|没在途|在途(?:量|库存)?(?:为|是)?[零0]", text):
            return "在途量为零", lambda r: r["inbound"] == 0 if r.get("inbound") is not None else None, False
        if re.search(r"有在途|在途的|在途库存|正在运输|在途中|还在途", text):
            return "有在途库存", lambda r: r["inbound"] > 0 if r.get("inbound") is not None else None, False
        if re.search(r"没有库存|没库存|零库存|无库存|库存为零|已售罄", text):
            return "可用库存为零", lambda r: r["available"] == 0 if r.get("available") is not None else None, False
        if re.search(r"有库存|有现货|有可用库存", text):
            return "有可用库存", lambda r: r["available"] > 0 if r.get("available") is not None else None, False
    return None


def select_stock(q, pairs):
    rule = _predicate(q)
    if not rule:
        return None
    label, matches, needs_cover = rule
    selected, unknown, eligible = [], 0, 0
    for store, row in pairs:
        if needs_cover and row.get("stock_pool") == "A_LOCAL":
            continue
        eligible += 1
        result = None if needs_cover and row.get("cover_days") is None else matches(row)
        if result is None:
            unknown += 1
        elif result:
            selected.append((store, row))
    if needs_cover:
        selected.sort(key=lambda pair: pair[1]["cover_days"])
    codes = list(dict.fromkeys(row["sku_code"] for _, row in selected))
    notes = []
    if not pairs:
        heading = "所选范围未查到库存记录，无法核实筛选条件。"
    elif not eligible:
        heading = f"本次仅查到国内中转仓，不计算销售覆盖天数，无法判断断货风险（筛选条件为{label}）。"
    elif eligible == unknown:
        heading = f"缺少有效数据，无法判断哪些商品符合“{label}”。"
    elif not selected:
        heading = f"可核对的记录中，未发现符合“{label}”的商品。"
    else:
        heading = f"{len(codes)} 款商品符合“{label}”，共 {len(selected)} 条分仓记录。"
        if label == "现货覆盖不足 7 天":
            heading = f"{len(codes)} 款商品有断货风险，现货覆盖不足 7 天。"
            notes.append("仅列出有风险的分仓，按可售天数从短到长排列。")
    if 0 < unknown < eligible:
        notes.append(f"{unknown} 条记录缺少筛选数据，未计入结果。")
    return Selection(selected, heading, notes, bool(unknown or not eligible))
