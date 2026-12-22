"""Small display facts for the planner. Conditions still read the original stock_levels."""
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation
from itertools import islice

from . import long_term


# Copy after the reader's authorization, filtering and presentation limit.
# Keep the condition inputs exactly as returned, including None and numeric zero.
_LEVEL_FIELDS = (
    "sku_code", "warehouse_code", "stock_pool", "available", "cover_days", "inbound",
    "on_hand", "reserved", "damaged", "inspection_hold", "avg_age_days", "daily_sales_7d",
    "sales_window_days", "sales_through",
)
_HOLDS = (("inspection_hold", "待检"), ("damaged", "次品"), ("reserved", "预留"))


def stock_level(row: dict, *, inspection: bool = False) -> dict:
    """Request-only facts shared by the inventory graph and the inspection reader."""
    return {
        **{key: row.get(key) for key in _LEVEL_FIELDS
           if key not in ("sales_through", "sales_window_days") or key in row},
        "source": "inventory_balances" if inspection else "get_sku_inventory",
    }


# Only public business codes can label a stock fact. A record's ref_id has this
# meaning on inventory balances, not on arbitrary UI destinations.
_SKU = r"SKU-[A-Z0-9]+(?:-[A-Z0-9]+)*"
_WAREHOUSE = r"[A-Z0-9]+(?:[-_][A-Z0-9]+)*"
_METRIC = re.compile(rf"({_SKU})@({_WAREHOUSE}) (可用库存|在途数量|现货覆盖|覆盖天数)")
_PRIVATE = re.compile(
    r"(?<![a-z])(?:select|insert|update|delete|drop|alter|truncate|grant|union|from)(?![a-z])"
    r"|(?:ref|todo|draft|trace|request|session|user|store|warehouse|sku|record|thread)_id"
    r"|request_key|allowed_\w+|_scope\b|_role\b|rag_document|kb_\w+",
    re.I,
)


def safe_text(text: str) -> bool:
    """Apply the chat privacy filter before clipping any historical or display text."""
    return long_term.acceptable(text) and not _PRIVATE.search(text)


def restricted(result) -> bool:
    """A composite must never reintroduce the text of a protected child."""
    return (
        not result.success
        or result.answer_status in {"denied", "refused"}
        or result.model_used == "history-redacted"
        or result.route in {"joint", "knowledge_rag", "permission_denied"}
        or any(e.source_type == "rag_document" for e in result.evidence)
        or any(restricted(part) for part in result.copilot_parts)
    )


def stock_read(result) -> bool:
    """A todo or a brief can link to balances without being an inventory read."""
    records = result.record_list
    return (
        result.route == "stock" or bool(result.stock_levels)
        or any(e.source_id in {"get_sku_inventory", "inventory_balances"} for e in result.evidence)
        or any(s.node in {"tool:get_sku_inventory", "tool:copilot_inspection"} for s in result.graph_trace)
        or bool(records and not records.supplement and any(
            r.stock is not None or (not r.todo_id and (r.module, r.tab) == ("inventory", "balances"))
            for r in records.items
        ))
        or any(stock_read(part) for part in result.copilot_parts)
    )


def _number(value):
    # Never stringify a container, an instruction, or an invalid measurement.
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal, str)):
        return None
    text = str(value)
    if len(text) > 32 or not re.fullmatch(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", text):
        return None
    try:
        return text if Decimal(text).is_finite() else None
    except InvalidOperation:
        return None


def _measure(label, value, unit):
    number = _number(value)
    return f"{label} {number} {unit}" if number is not None else f"{label}未知"


def _sales_basis(level):
    days = level.get("sales_window_days")
    window = f"{days} 天" if type(days) is int and days in (7, 14, 30) else "未知"
    if "sales_window_days" not in level:
        window = "缺失"
    through = level.get("sales_through")
    try:
        cutoff = date.fromisoformat(through).isoformat() if isinstance(through, str) else "未知"
    except ValueError:
        cutoff = "未知"
    if "sales_through" not in level:
        cutoff = "缺失"
    return f"销量窗口 {window}，销量截至 {cutoff}"


def _stock_line(code, warehouse, available, inbound, cover, *, local=False, age=None, as_of=None, level=None):
    if not (isinstance(code, str) and re.fullmatch(_SKU, code)
            and isinstance(warehouse, str) and re.fullmatch(_WAREHOUSE, warehouse)):
        return None
    level = level or {}
    source = level.get("source")
    parts = [f"{code} · {warehouse}"]
    if source == "inventory_balances":
        parts.extend(_measure(label, level.get(key), "件") for key, label in _HOLDS)
    parts.extend((_measure("可用库存", available, "件"), _measure("在途", inbound, "件")))
    if source != "inventory_balances":
        parts.append("国内中转，现货覆盖不适用" if local else _measure("现货覆盖", cover, "天"))
        if age is not None:
            parts.append(_measure("平均库龄", age, "天"))
        parts.extend(_measure(label, level[key], "件") for key, label in _HOLDS if key in level)
    if local:
        parts.append("销量窗口与截止日不适用")
    else:
        parts.append(_sales_basis(level))
    if isinstance(as_of, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", as_of):
        # A report can have a conservative cross-warehouse cutoff. It is
        # never a substitute for missing per-warehouse sales data.
        if source == "inventory_balances":
            parts.append(f"库存业务日 {as_of}")
        elif not source and "sales_window_days" not in level and "sales_through" not in level:
            parts.append(f"报告日期 {as_of}")
    if source == "inventory_balances":
        parts.append("来源为待检与不可售库存查询")
    elif source == "get_sku_inventory":
        parts.append("来源为分仓库存查询")
    return "，".join(parts)


def _stock_lines(result):
    # One authoritative representation per read. Never fill a missing value
    # from a weaker representation, or join two stores by SKU and warehouse.
    if result.stock_levels:
        for row in result.stock_levels:
            yield _stock_line(
                row.get("sku_code"), row.get("warehouse_code"), row.get("available"),
                row.get("inbound"), row.get("cover_days"), age=row.get("avg_age_days"),
                local=row.get("stock_pool") == "A_LOCAL", as_of=result.data_as_of, level=row,
            )
        return
    records = result.record_list.items if result.record_list else ()
    if any(item.stock is not None for item in records):
        for item in records:
            if (item.module == "inventory" and item.tab == "balances"
                    and not item.todo_id and item.stock is not None):
                stock = item.stock
                yield _stock_line(
                    item.ref_id, item.warehouse_code, stock.available, stock.inbound, stock.cover,
                    local=stock.local, age=stock.age,
                    level={"sales_window_days": stock.window, "sales_through": stock.sales_through},
                )
        return
    for item in result.evidence:
        # The reader emits this exact metric key. Do not parse title, value
        # prose, calculation_note, or arbitrary source identifiers.
        if (item.source_type != "domain_tool" or item.source_id != "get_sku_inventory"
                or not (match := _METRIC.fullmatch(item.metric))):
            continue
        code, wh, label = match.groups()
        unit = "天" if label in {"现货覆盖", "覆盖天数"} else "件"
        if item.unit == unit and _number(item.value) is not None:
            yield f"{code} · {wh}，{_measure(label, item.value, unit)}"


def _lines(result):
    if (result.route in {"conversation", "execution_history"} or result.answer_status == "clarify"
            or result.model_used == "local-case-calculation"
            or any(s.node == "case_analysis" for s in result.graph_trace)
            or any(e.source_id == "case_math" for e in result.evidence)):
        return
    if result.copilot_parts:
        for part in result.copilot_parts:
            yield from _lines(part)
        return
    if stock_read(result):
        yield from _stock_lines(result)
        return
    # Keep public order numbers and SKUs, not private UI controls echoed
    # inside an otherwise displayable line. Never serialize record objects.
    hidden = {result.trace_id}
    if result.record_list:
        for item in result.record_list.items:
            if item.todo_id:
                hidden.update((item.todo_id, item.ref_id))
            elif item.ref_id != item.title and not re.fullmatch(_SKU, item.ref_id):
                hidden.add(item.ref_id)
    if result.draft_ref:
        hidden.update((result.draft_ref.draft_id, result.draft_ref.request_key, result.draft_ref.graph_thread_id))
    for line in result.summary.replace("【演示数据】", "").splitlines():
        if not any(key and key in line for key in hidden):
            yield line
    # Only the rendered group preview, never the SQL or drill-down samples.
    if table := result.sql_result:
        for row in table.rows[:5]:
            if len(row) == len(table.columns) and not any("\n" in cell or "\r" in cell for cell in row):
                yield "，".join(f"{k} {v}" for k, v in zip(table.columns, row))


def project_observations(result, index: int) -> dict[str, str]:
    """Number up to twelve authorized display lines, preserving the caller's task index."""
    if restricted(result):
        return {}
    lines = (line.strip() for line in _lines(result) if line)
    eligible = (line for line in lines if 0 < len(line) <= 220 and safe_text(line))
    return {f"{index}.{i}": line for i, line in enumerate(islice(eligible, 12), 1)}
