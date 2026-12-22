"""Build one planner input and resolve candidate references from an authorized snapshot.

The caller supplies recent_context (newest first) and, for social turns only,
an already scoped Recall. No reads, offer consumption, or authorization here.
"""
from __future__ import annotations

import re
import unicodedata

from app.ai import chat_history
from app.ai.schemas import StockMetric
from app.domains.inventory.operations import FBA_SETTLEMENT_STORES

from . import conversation, offers, product_context
from .conditions import IF, OP, OTHERWISE, THEN
from .demo import normalize_period
from .metrics import requested_stores
from .observations import restricted, safe_text, stock_read
from .phrasing import request_body
from .planning import GUIDANCE, sku_codes, warehouse_ids


def _history(turns, recall):
    active = {item["trace"] for item in recall.entries} if recall else set()
    for turn in reversed(turns):
        result, question = turn["result"], turn["question"]
        if restricted(result) or question == chat_history.HIDDEN or not safe_text(question):
            continue
        reply = ""
        if result.route == "conversation":
            if recall is None or result.model_used in chat_history.MEMORY_CONTROLS:
                continue
            stamp = int(turn.get("stamp") or 0)
            if recall.barrier and stamp <= recall.barrier:
                continue
            social, text = conversation.split_turn(question)
            if stamp and not social and result.trace_id not in active:
                continue
            if (conversation.introduced_name(text) or conversation.NAME_QUESTION.fullmatch(text)
                    or conversation.FORGET_NAME.fullmatch(text)):
                continue
            if safe_text(result.summary):
                reply = chat_history.plain_reply(result.summary)[:260]
        yield {
            "question": question[:240],
            "route": result.route,
            "reply": reply,
            "tools": [s.node for s in result.graph_trace
                      if re.fullmatch(r"tool:[a-zA-Z_][a-zA-Z0-9_.-]*", s.node) and safe_text(s.node)][:5],
        }


def _social_choice(question, turns):
    """Also protect direct callers using the default flags. Match only, never take an offer."""
    short = offers.clean(question).rstrip("？?")
    return (
        any(pattern.fullmatch(short) for pattern in (offers.YES, offers.NO, offers.ALL))
        or (offers.INDEX.fullmatch(short) and (not turns or turns[0]["result"].route == "conversation"))
    )


def build_planner_payload(*, question, turns, recall=None, rule=None,
                          acknowledgement=False, social_index=False) -> dict:
    """Keep user statements separate from current, initially empty tool observations."""
    turns = turns[:6]  # Same window as chat_history.recent_context.
    if rule:
        recall = None
    payload = {
        "question": question,
        "history": list(_history(turns, recall)),
        "observations": [],
    }
    if recall and not (acknowledgement or social_index or _social_choice(question, turns)):
        exclude = {
            turn["result"].trace_id for turn in turns
            if not recall.barrier or int(turn.get("stamp") or 0) > recall.barrier
        }
        # long_term.load has already applied topic-specific forgetting and corrections.
        # Its barrier applies to recent chat replay, not to unrelated older topics.
        related = recall.related(question, exclude=exclude)
        memories = [
            {
                "date": row["date"],
                "user": row["question"][:280],
                "assistant": row["reply"][:180] if safe_text(row["reply"]) else "",
            }
            for row in reversed(related) if safe_text(row["question"])
        ]
        if memories:
            payload["memories"] = memories
    if rule:
        payload["inventory_rule"] = {
            "scope": rule.scope, "condition": rule.text, "yes": rule.yes, "no": rule.no,
        }
    return payload


# Accept entire single-subject follow-ups only. In particular, a number from
# an example, a threshold, an ordinal, or a second goal cannot be swallowed.
_REF = r"(?:它|该(?:商品|产品)|[这那]款(?:商品|产品)?|[这那]个(?:商品|产品))"
_CODE = r"(?:SKU-[A-Z0-9]+(?:-[A-Z0-9]+)*|A\d{3})"
_WAREHOUSE_CODE = r"FBA-?US(?:-ONT8)?|FBA-?UK(?:-BHX4)?|ONT8|BHX4|SZ-CN"
_UNSUPPORTED = r"(?:日本|德国|法国|加拿大|澳大利亚|澳洲)[站仓]?|[日德法加澳][站仓]"
_PLACE = (
    r"(?:[英美]国?[站区仓]|[英美]国|美西仓|深圳(?:中转)?仓|国内(?:中转)?仓|"
    rf"{_WAREHOUSE_CODE}|US|UK|{_UNSUPPORTED})"
)
_MEASURE = (
    r"(?:(?:可用|可售|现货)?库存|可售|在途(?:数量|库存)?|平均库龄|库龄|(?:现货|库存|可售)?覆盖(?:天数)?|可售天数)"
    r"(?:还有|还剩|有|剩|是)?(?:多少件?|几件|多少天|几天|怎么样|如何)?"
    r"|(?:库存|现货|可售库存)?(?:大概|大约)?还?(?:够卖|能卖|能撑|够撑|能维持|够用|能覆盖)(?:几天|多少天|多久)"
    r"|(?:还有|还剩|剩下|剩)(?:多少件?|几件)(?:货|可用库存|库存|在途)?"
)
_FOLLOW = re.compile(
    r"(?P<lead>那(?:么)?|回到|换成?|改成|切到|切换到|再看|再查)?"
    rf"(?P<subject>(?:(?:在|的|换成?|改成|和|与|、)?(?:{_REF}|{_CODE}|{_PLACE})[，,]?){{0,4}})"
    rf"的?(?:目前|现在|当前|实际)?(?P<measure>{_MEASURE})?(?:呢|呀|吗|啊|吧)?[。？?！!]*",
    re.I,
)
_RATE = r"(?:(?:日均|平均)?销量|日销(?:量)?|销售速度|销售速率|销售量)"
_WINDOW = re.compile(
    rf"(?P<prefix>(?:按照?|(?<![够可])用|以|改用|换成|改成)?(?:最近|近|过去)?)"
    rf"(?P<count>[\d零一二两三四五六七八九十百几多半.]+)(?P<unit>天|日|个?周|星期|个?月)"
    rf"(?P<rate>的?{_RATE})?"
)
_COVERAGE = re.compile(
    r"(?:库存|现货|可售)覆盖|覆盖天数|可售天数|(?:卖|撑|维持|够用|覆盖)(?:几天|多久|多少天)"
    rf"|(?:覆盖|库存|可售)(?:{OP})(?:\d+(?:\.\d+)?|[零一二三四五六七八九十两]+)天"
)
_CALC = re.compile(r"(?:来|去)?(?:计算|估算|算|预计|预估|推算|估计|估一估)+的?[，,]?")
_WINDOW_DAYS = {7, 14, 30}
_HYPOTHESIS = re.compile(r"假设|假定|题设|按这个速度")
_GIVEN = re.compile(r"假设|假定|题设|按这个速度|\d+(?:\.\d+)?件")
_REPLENISHMENT_CALC = re.compile(
    r"测算.{0,4}补货|计算.{0,4}补货|补货(?:测算|计算|数量|量|建议)|采购(?:补货|数量|量)|"
    r"目标覆盖|补到(?:能卖|覆盖)|补多少|补几件"
)
_TASK_BREAK = re.compile(
    r"[;；\n]|(?:然后|另外|顺便)(?:再)?|(?:同时|以及|并且|并|再)(?=(?:帮我)?(?:查|看|核对|列|算|测算))"
)
_GOAL = re.compile(r"待办|广告|ACOS|利润|销售额|销量|发货|订单|退款|售后|物流|采购|库存|覆盖|在途|库龄|补货", re.I)


def _stock_parts(text):
    return [part.strip("，,。 ") for part in _TASK_BREAK.split(text) if part.strip("，,。 ")]


def _comparison(question):
    return len(sku_codes(question)) > 1 and bool(re.search("比较|对比|分别|各自|哪个|哪款", question))


def _multiple_goals(question):
    parts = _stock_parts(question)
    if len(parts) > 1 and sum(bool(_GOAL.search(p) or _COVERAGE.search(p)) for p in parts) > 1:
        return True
    # A coordinated second business object can omit the verb. A list of
    # warehouses, a compound filter or a sales basis alone is not a new task.
    return bool(_COVERAGE.search(question) and re.search(
        r"(?:并且|以及|同时|和|与|及)\s*(?:我的|本人)?(?:待办|广告|利润|订单|退款|采购|物流)", question
    ))


def _stock_clause(question):
    # Prefer Rule.scope at the call site. Never scan a THEN/ELSE branch for
    # the denominator, even when handed the whole conditional question.
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", question))
    text = OTHERWISE.split(text, 1)[0]
    marker = IF.search(text)
    if marker:
        text = text[:marker.start()] if marker.start() else THEN.split(text[marker.end():], 1)[0]
    return request_body(normalize_period(text)).strip(",。;")


def _extract_window(body):
    """Keep evidence of an invalid duration even if the subject grammar fails."""
    windows = set()

    def consume(match):
        if not (match["prefix"] or match["rate"]):
            return match[0]  # A bare threshold or replenishment target.
        if not match["rate"] and body[match.end():].startswith(("的补货", "补货", "的采购", "采购")):
            return match[0]
        count = match["count"]
        if match["unit"] in ("周", "个周", "星期"):
            count = normalize_period(count + "天")[:-1]
            factor = 7
        elif match["unit"] in ("天", "日"):
            factor = 1
        else:
            factor = None
        value = int(count) * factor if factor and count.isdecimal() and len(count) <= 3 else None
        windows.add(value)
        return ""

    rest = _WINDOW.sub(consume, body)
    if (re.search(rf"(?:最近|过去|近|按).{{0,6}}(?:天|周|月|日|星期)的?{_RATE}", rest)
            or re.search(rf"(?:本|上|这)(?:个)?(?:月|周|星期)的?{_RATE}", rest)
            or re.search(r"\d+(?:天|周)?(?:到|至|或|[-~、])\d+(?:天|周)", body)):
        windows.add(None)
    return rest, windows


def _parse_stock(question):
    body = _stock_clause(question)
    rest, windows = _extract_window(body)
    if windows:
        rest = _CALC.sub("", rest).strip(",")
    match = _FOLLOW.fullmatch(rest) if len(rest) <= 120 else None
    if windows and re.search(_RATE, body) and not _COVERAGE.search(body):
        return None, set()
    return match, windows


def _metric(measure):
    if not measure:
        return None
    if "库龄" in measure:
        return StockMetric.AVERAGE_AGE
    if "在途" in measure:
        return StockMetric.INBOUND
    if any(word in measure for word in ("卖", "撑", "维持", "够用", "覆盖", "天", "多久")):
        return StockMetric.COVERAGE_DAYS
    return StockMetric.AVAILABLE


def _current_window(windows, selected):
    if (len(windows) > 1 or not windows <= _WINDOW_DAYS
            or (selected is not None and (type(selected) is not int or selected not in _WINDOW_DAYS))
            or (windows and selected is not None and selected not in windows)):
        raise ValueError("请统一本轮问题和页面选择的销量窗口，支持 7、14 或 30 天。")
    if windows:
        return next(iter(windows)), "question"
    return (selected, "page") if selected is not None else (None, None)


def parse_stock_window(question, selected_days=None) -> dict:
    """Resolve only the inventory coverage basis, independently of object binding."""
    if _comparison(question):
        return {"status": "not_applicable", "sales_window_days": None, "window_source": None}
    clause = _stock_clause(question)
    status, days, source = "not_applicable", None, None
    if _COVERAGE.search(clause) and not (_HYPOTHESIS.search(clause) or _REPLENISHMENT_CALC.search(clause)):
        # Independent sales requests are not a denominator of a later read.
        parts = _stock_parts(clause)
        cover_parts = [part for part in parts if _COVERAGE.search(part)]
        if len(cover_parts) != 1:
            return {"status": "ambiguous", "sales_window_days": None, "window_source": None}
        clause = cover_parts[0]
        _, windows = _extract_window(clause)
        try:
            days, source = _current_window(windows, selected_days)
            status = "resolved" if days is not None else "unspecified"
        except ValueError:
            status = "ambiguous"
    return {"status": status, "sales_window_days": days, "window_source": source}


def stock_read_goal(question, selected_days=None):
    """Direct stock reads and plan gates must not silently discard an explicit period."""
    window = parse_stock_window(question, selected_days)
    if window["status"] == "ambiguous":
        raise ValueError("请统一本轮问题和页面选择的销量窗口，支持 7、14 或 30 天。")
    if window["status"] != "not_applicable":
        return StockMetric.COVERAGE_DAYS, window["sales_window_days"]
    match, _ = _parse_stock(question)
    return (_metric(match["measure"]) if match else None), None


def _prior_goal(turn):
    """Keep conflicting windows visible until the current selection is known."""
    if not turn or not stock_read(turn["result"]):
        return None, set()
    result = turn["result"]
    records = result.record_list
    if not records or records.supplement or result.answer_status != "answered":
        return None, set()
    items = [item for item in records.items if (item.module, item.tab) == ("inventory", "balances")
             and not item.todo_id]
    if not items or len(items) != len(records.items):
        return None, set()
    metrics = {item.stock.active_metric if item.stock else None for item in items}
    match, requested = _parse_stock(turn["question"])
    metric = next(iter(metrics)) if len(metrics) == 1 else None
    if metrics == {None}:
        # Legacy recordings have no focus. Accept only an unambiguous user
        # question backed by real inventory links, never answer or trace prose.
        metric = _metric(match["measure"]) if match else None
    if metric != StockMetric.COVERAGE_DAYS:
        return metric, set()
    windows = set()
    default_seen = False
    for item in items:
        stock = item.stock
        if stock and not stock.local:
            # Old display rows always had a window, including a default 7.
            if stock.window_source == "default" or (
                stock.window_source in (None, "unknown") and stock.window == 7 and not requested
            ):
                default_seen = True
                continue
            windows.add(stock.window)
    if (requested and requested != windows) or (default_seen and windows):
        windows.add(None)
    return metric, windows


def _last_business(turns):
    for turn in turns[:6]:
        result = turn["result"]
        if (restricted(result) or turn["question"] == chat_history.HIDDEN
                or result.answer_status not in {"answered", "partial"}):
            return None
        if (result.model_used == "local-case-calculation"
                or any(s.node in {"case_analysis", "offer"} for s in result.graph_trace)
                or any(e.source_id == "case_math" for e in result.evidence)
                or any(word in turn["question"] for word in ("假设", "假如", "题设", "假定"))):
            return None
        if result.route not in {"conversation", "execution_history"}:
            return turn
    return None


def _ambiguous(*keys):
    # Never give a caller a partially executable object on a conflict.
    return {"status": "ambiguous", "bindings": {}, "sources": {}, "missing": list(keys)}


def _current(question, params):
    # Preserve token boundaries for sku_codes. Normalize spaces in locations
    # just as in _FOLLOW, without treating a SKU suffix as a country.
    locations = re.sub(_CODE, " ", question, flags=re.I)
    text = re.sub(r"\s+", "", locations)
    text = text.replace("美仓", "美国仓").replace("英仓", "英国仓")
    explicit = {
        "sku_code": sku_codes(question),
        "store_id": requested_stores(text, None) | requested_stores(locations, None),
        "warehouse_id": warehouse_ids(text),
    }
    bindings, sources, conflicts = {}, {}, []
    for key, values in explicit.items():
        value = params.get(key)
        if value is not None and not isinstance(value, str):
            conflicts.append(key)
            continue
        if value and key == "sku_code":
            if not re.fullmatch(_CODE, value.strip(), re.I):
                conflicts.append(key)
                continue
            value = value.strip().upper()
            if re.fullmatch(r"A\d{3}", value):
                value = "SKU-" + value
        if len(values) > 1 or (values and value and value not in values):
            conflicts.append(key)
        elif values:
            bindings[key], sources[key] = next(iter(values)), "question"
        elif value:
            bindings[key], sources[key] = value, "page"
    return bindings, sources, conflicts


def _previous(turn, bindings, sources, invalidated):
    """Inherit one verified product link, never values or an older matching turn."""
    result = turn["result"]
    if result.copilot_parts or len(result.copilot_plan) > 1:
        return _ambiguous("task")
    if result.record_list and (result.record_list.supplement or any(r.todo_id for r in result.record_list.items)):
        return _ambiguous("sku_code")
    try:
        products = product_context.latest([turn])
    except ValueError:
        return _ambiguous("sku_code", "store_id", "warehouse_id")
    if not products:
        return None if "sku_code" in bindings else _ambiguous("sku_code")
    codes = {ref.code for ref in products.members}
    if "sku_code" not in bindings:
        if len(codes) != 1 or products.limited:
            return _ambiguous("sku_code")
        code = next(iter(codes))
        if not re.fullmatch(_CODE, code, re.I):
            return _ambiguous("sku_code")
        bindings["sku_code"], sources["sku_code"] = code, "previous_turn"
    elif codes != {bindings["sku_code"]}:
        # A new page selection must not pick up the old product's filters.
        invalidated.append("sku_code")
        if bindings["sku_code"] not in codes:
            if products.store_id or any(r.store_id for r in products.members):
                invalidated.append("store_id")
            if products.warehouse_id or any(r.warehouse_code for r in products.members):
                invalidated.append("warehouse_id")
            return None

    members = [ref for ref in products.members if ref.code == bindings["sku_code"]] or products.members
    stores = {ref.store_id for ref in members if ref.store_id}
    if products.store_id:
        stores.add(products.store_id)
    if "store_id" in bindings and stores != {bindings["store_id"]}:
        # Changing site (also from an unspecified site) invalidates every old warehouse.
        if stores:
            invalidated.append("store_id")
        if products.warehouse_id or any(r.warehouse_code for r in members):
            invalidated.append("warehouse_id")
        return None
    if len(stores) > 1:
        return _ambiguous("store_id")
    if stores and "store_id" not in bindings:
        store = next(iter(stores))
        bound = FBA_SETTLEMENT_STORES.get(bindings.get("warehouse_id"))
        if not bound or bound == store:
            bindings["store_id"], sources["store_id"] = store, "previous_turn"
        else:
            invalidated.append("store_id")
    if "warehouse_id" in bindings:
        if ((products.warehouse_id and bindings["warehouse_id"] != products.warehouse_id)
                or any(r.warehouse_code and warehouse_ids(r.warehouse_code) != {bindings["warehouse_id"]}
                       for r in members)):
            invalidated.append("warehouse_id")
        return None

    if stock_read(result) and not turn.get("warehouse_id") and any(not r.warehouse_code for r in members):
        return _ambiguous("warehouse_id")
    warehouses = {products.warehouse_id} if products.warehouse_id else set()
    for ref in members:
        if ref.warehouse_code:
            # warehouse_ids also matches substrings in prose. An unfamiliar
            # catalog code containing "ONT8" is not a verified ONT8 alias.
            if not re.fullmatch(_WAREHOUSE_CODE, ref.warehouse_code):
                return _ambiguous("warehouse_id")
            mapped = warehouse_ids(ref.warehouse_code)
            if len(mapped) != 1:
                return _ambiguous("warehouse_id")
            warehouses.update(mapped)
    if len(warehouses) > 1:
        return _ambiguous("warehouse_id")
    if warehouses:
        bindings["warehouse_id"], sources["warehouse_id"] = next(iter(warehouses)), "previous_turn"
    return None


def resolve_stock_request(*, question, params, turns) -> dict:
    """Resolve a single stock goal. Only a resolved result has executable candidates."""
    skip = {"status": "not_applicable", "bindings": {}, "sources": {}, "missing": []}
    if (params.get("query_mode") or len(question) > 120 or _comparison(question) or _multiple_goals(question)
            or IF.search(question) or GUIDANCE.search(question)
            or _GIVEN.search(question) or re.search("否则|补货|采购", question)):
        return skip
    match, windows = _parse_stock(question)
    if not match:
        if windows and _COVERAGE.search(question):
            # The window is meaningful but unexplained text could be a new
            # product, warehouse or another goal. Do not silently reuse scope.
            try:
                _current_window(windows, params.get("sales_window_days"))
            except ValueError:
                return _ambiguous("sales_window_days")
            return _ambiguous("active_metric")
        return skip
    subject, measure = match["subject"], match["measure"]
    reference = re.search(_REF, subject)
    change = bool(match["lead"] or "呢" in question)
    explicit = _metric(measure)
    bindings, sources, conflicts = _current(question, params)
    # A fully specified read owns its scope. Store and warehouse are optional
    # filters, never implicit requirements from a previous unrelated task.
    independent = bool(explicit and ("sku_code" in bindings or "sku_code" in conflicts))
    last = None if independent else _last_business(turns)
    stock = last is not None and stock_read(last["result"])
    days = window_source = None
    if windows or (explicit == StockMetric.COVERAGE_DAYS and params.get("sales_window_days") is not None):
        try:
            days, window_source = _current_window(windows, params.get("sales_window_days"))
        except ValueError:
            return _ambiguous("sales_window_days")
    if not measure:
        if last and (reference or change) and (last["result"].copilot_parts or len(last["result"].copilot_plan) > 1):
            return _ambiguous("task")
        if reference and last and not stock:
            try:
                products = product_context.latest([last])
            except ValueError:
                return _ambiguous("sku_code")
            if products and len({item.code for item in products.members}) > 1:
                return _ambiguous("sku_code")
        # "换英国呢" after sales, SQL, an expired offer, etc. stays on its original path.
        if not stock or not (windows or reference or (change and re.search(rf"{_CODE}|{_PLACE}", subject, re.I))):
            return skip
        if any(s.node == "tool:copilot_inspection" for s in last["result"].graph_trace):
            return skip
    elif not stock and re.fullmatch(r"(?:还有|还剩|剩下|剩)(?:多少件?|几件)", measure):
        return skip
    elif not reference and not (change and stock) and "实际" not in question and not windows and not (
            independent and (change or conflicts or "store_id" in bindings or explicit == StockMetric.COVERAGE_DAYS)):
        if subject or not re.search(r"卖|撑|够用|维持|覆盖|还剩", measure):
            return skip

    if conflicts:
        return _ambiguous(*conflicts)
    if re.search(_CODE, subject, re.I) and sources.get("sku_code") != "question":
        return _ambiguous("sku_code")
    if re.search(_UNSUPPORTED, subject):
        return _ambiguous("store_id")
    if not measure and not windows and not reference and "question" not in sources.values():
        return _ambiguous("store_id", "warehouse_id")
    invalidated = []
    if last:
        if missing := _previous(last, bindings, sources, invalidated):
            return missing
    elif "sku_code" not in bindings:
        return _ambiguous("sku_code")

    for key in ("store_id", "warehouse_id"):
        if key in bindings and not (isinstance(bindings[key], str) and re.fullmatch(r"[\w.-]+", bindings[key])):
            return _ambiguous(key)
    store = bindings.get("store_id")
    warehouse = bindings.get("warehouse_id")
    if store and warehouse in FBA_SETTLEMENT_STORES and FBA_SETTLEMENT_STORES[warehouse] != store:
        return _ambiguous("store_id", "warehouse_id")
    prior_metric, prior_windows = _prior_goal(last)
    page = params.get("active_metric")
    if page is not None:
        try:
            page = StockMetric(page)
        except ValueError:
            return _ambiguous("active_metric")
        if explicit and page != explicit:
            return _ambiguous("active_metric")
    metric = explicit or page or prior_metric
    if metric is None:
        return _ambiguous("active_metric")
    if prior_metric and metric != prior_metric:
        invalidated.append("active_metric")
    if metric == StockMetric.COVERAGE_DAYS:
        if not explicit and days is None and params.get("sales_window_days") is not None:
            try:
                days, window_source = _current_window(windows, params["sales_window_days"])
            except ValueError:
                return _ambiguous("sales_window_days")
        if days is None and prior_windows and "sku_code" not in invalidated:
            if len(prior_windows) != 1 or not prior_windows <= _WINDOW_DAYS:
                return _ambiguous("sales_window_days")
            days, window_source = next(iter(prior_windows)), "previous_turn"
        if days is None:
            window_source = "default"
    elif windows:
        return _ambiguous("active_metric")
    if prior_windows and (prior_windows != {days} or "sku_code" in invalidated):
        invalidated.append("sales_window_days")
    return {
        "status": "resolved", "bindings": bindings, "sources": sources, "missing": [],
        "active_metric": metric, "metric_source": "question" if explicit else "page" if page else "previous_turn",
        "sales_window_days": days, "window_source": window_source, "invalidated": invalidated,
    }


def resolve_stock_context(*, question, params, turns) -> dict:
    """Keep the original four-key contract for callers that only handle identifiers."""
    request = resolve_stock_request(question=question, params=params, turns=turns)
    return {key: request[key] for key in ("status", "bindings", "sources", "missing")}
