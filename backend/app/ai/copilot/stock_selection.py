"""Apply the same predicate to fresh, authorized warehouse rows in both chat paths."""
from dataclasses import dataclass
from decimal import Decimal
import re
import unicodedata

from app.ai.schemas import ConditionCheck

from .conditions import ATOM, FIELDS, OP, Expression, TestValue, parse_expression
from .planning import LOW_COVER, SELLING_OUT, STOCK_RISK


WHICH = re.compile(r"哪些|哪几|哪个|哪款|有没有|只看|只列|只要|仅看|筛选|筛出|列出|找出|谁|几款|多少款")
REVIEW = re.compile(rf"补充|补货|要补|需补|备货|断货|缺货|不够卖|库存不足|{SELLING_OUT.pattern}")
SLOW = re.compile("滞销|卖不动|堆仓|积压")

HOLD_FIELDS = {"待检": "inspection_hold", "次品": "damaged", "预留": "reserved"}
_FIELD_ORDER = (
    "cover_days", "inbound", "on_hand", "reserved", "damaged", "inspection_hold",
    "avg_age_days", "daily_sales_7d", "available",
)
_FIELD_ANY = "|".join(f"(?:{FIELDS[key][2]})" for key in _FIELD_ORDER)
_FIELD = re.compile(_FIELD_ANY)
_PRESENCE = re.compile(
    rf"(?<!所)(?<!拥)(?<!具)(?P<mark>没有|还有|仍有|存在|不含|不带|没|无|有)(?P<field>{_FIELD_ANY})"
)
_POST_PRESENCE = re.compile(rf"(?P<field>{_FIELD_ANY})(?P<mark>没有了|没了|没有)")
_POSITIVE_MARKS = {"有", "还有", "仍有", "存在"}
_AND_TOKENS = ("并且", "而且", "同时", "以及", "和", "与", "及", "且", "并", "、", "&&")
_OR_TOKENS = ("或者", "或是", "或", "||")
_JOIN_TOKENS = sorted(
    [(word, "且") for word in _AND_TOKENS] + [(word, "或") for word in _OR_TOKENS],
    key=lambda item: len(item[0]), reverse=True,
)
_NOUN_JOIN = re.compile("|".join(re.escape(word) for word, _ in _JOIN_TOKENS))
_COMPARATOR_NUMBER = re.compile(
    r"(?:不超过|不低于|大于等于|小于等于|不等于|恰好为|大于|超过|高于|多于|至少|不少于|达到|"
    r"低于|不足|不到|少于|小于|至多|最多|等于|不为|为|是|>=|<=|==|!=|≠|>|<|=)\s*"
    r"[零一二两三四五六七八九十\d]"
)
_INCOMPLETE_QUANTITY = re.compile(
    rf"(?:{_FIELD_ANY})[^\d零一二两三四五六七八九十且或，,。；;]{{0,4}}[零一二两三四五六七八九十\d]"
)
_TAIL_VERB = r"(?:列出|列一下|列出来|列个清单|展示|显示)"
_TAIL_ACTION = re.compile(
    rf"(?:[，,。；;？?]|(?<=[呢吗吧]))\s*(?:(?:麻烦|请|辛苦|拜托)(?:你)?|帮我|给我|帮忙)*\s*"
    rf"{_TAIL_VERB}(?:一下|出来)?(?:吧|呢|啊|吗)?\s*[。！!？?]*$"
)
_ANNOTATION = re.compile(
    rf"[，,。；;？?]*(?:并且|并|同时)?(?:请|麻烦)?(?:标注|标出|注明)(?:一下)?"
    rf"(?:{_FIELD_ANY})(?:的?数量|件数)?(?:[、和及](?:{_FIELD_ANY}))*[。！!？?]*$"
)


def strip_display_suffix(question):
    """Remove trailing courtesy/display clauses without changing business conditions."""
    text = re.sub(r"\s+", "", question)
    while match := _TAIL_ACTION.search(text):
        text = text[:match.start()].rstrip("，,")
    text = _ANNOTATION.sub("", text).rstrip("？?。！!")
    return re.sub(r"(?:呢|呀|啊|吗|吧)$", "", text)


def _field_key(text):
    for key in _FIELD_ORDER:
        if re.fullmatch(FIELDS[key][2], text):
            return key
    raise ValueError("无法识别库存指标。")


def _presence_expression(field, positive):
    key = _field_key(field)
    unit, label, _ = FIELDS[key]
    return f"{label}{'大于' if positive else '等于'}0{unit}"


def _rewrite_presence(text):
    text = _POST_PRESENCE.sub(lambda match: _presence_expression(match["field"], False), text)
    output, pos = [], 0
    while pos < len(text):
        match = _PRESENCE.search(text, pos)
        if not match:
            output.append(text[pos:])
            break
        positive = match["mark"] in _POSITIVE_MARKS
        # "还有次品库存至少2件" already specifies a threshold. Do not insert >0.
        if positive and ATOM.match(text, match.start("field")):
            output.append(text[pos:match.start()] + match["field"])
            pos = match.end()
            continue
        parts = [_presence_expression(match["field"], positive)]
        joiners, end = [], match.end()
        while True:
            joiner = _NOUN_JOIN.match(text, end)
            if not joiner:
                break
            join_type = "或" if joiner[0] in _OR_TOKENS else "且"
            field = _FIELD.match(text, joiner.end())
            if not field or (not positive and join_type == "或") or ATOM.match(text, field.start()):
                break
            joiners.append(join_type)
            parts.append(_presence_expression(field[0], positive))
            end = field.end()
        expression = parts[0]
        for join_type, part in zip(joiners, parts[1:]):
            expression += join_type + part
        output.append(text[pos:match.start()] + expression)
        pos = end
    return "".join(output)


def _normalize_filter_text(q):
    text = unicodedata.normalize("NFKC", strip_display_suffix(q))
    text = re.sub(r"\s+", "", text)
    text = re.sub(r"(?:可售库存|可用库存|库存|现货|可售)?(?:撑|卖|维持)不到(?=[\d一二三四五六七八九十]+天)", "覆盖不足", text)
    text = re.sub(rf"(?:可售|库存|可用库存)(?=(?:{OP})[\d一二三四五六七八九十]+天)", "覆盖", text)
    return text


def _scan_atoms(text):
    atoms, pos = [], 0
    while pos < len(text):
        match = ATOM.match(text, pos)
        if match:
            atoms.append(match)
            pos = match.end()
        else:
            pos += 1
    return atoms


def _joiner(gap):
    text = re.sub(r"[\s，,；;。]", "", gap).strip("的呢吗呀啊吧")
    if not text:
        return "且" if re.search(r"[，,、；;。]", gap) else None
    types, pos = [], 0
    while pos < len(text):
        for word, kind in _JOIN_TOKENS:
            if text.startswith(word, pos):
                types.append(kind)
                pos += len(word)
                break
        else:
            return None
    return types[0] if types and len(set(types)) == 1 else None


def _residual(text, atoms):
    pieces, pos = [], 0
    for atom in atoms:
        pieces.append(text[pos:atom.start()])
        pos = atom.end()
    pieces.append(text[pos:])
    return "".join(pieces)


_EDGE_PREFIX_CONNECTOR = re.compile(r"(?:并且|而且|以及|和|与|及|且|并|或者|或是|或|、|&&|\|\|)$")
_EDGE_SUFFIX_CONNECTOR = re.compile(r"(?:并且|而且|同时|以及|和|与|及|且|并|或者|或是|或|、|&&|\|\|)")


def _check_edge_connectors(text, start, end):
    trim = " \t\n,，。；;？?！!的呢吗呀啊吧"
    prefix = text[:start].strip(trim)
    suffix = text[end:].strip(trim)
    if ((prefix and _EDGE_PREFIX_CONNECTOR.search(prefix))
            or (suffix and _EDGE_SUFFIX_CONNECTOR.match(suffix))
            or (suffix and re.search(rf"(?:{_EDGE_SUFFIX_CONNECTOR.pattern})$", suffix))):
        raise ValueError("条件在连接词处中断，请补全后再查询。")


def _validate_residual(text, atoms):
    residual = _residual(text, atoms)
    if _COMPARATOR_NUMBER.search(residual):
        raise ValueError("存在未能完整识别的数量条件，请明确指标、比较符和单位。")
    _check_edge_connectors(text, atoms[0].start(), atoms[-1].end())
    for match in _FIELD.finditer(residual):
        key = _field_key(match[0])
        if key == "daily_sales_7d":
            raise ValueError("日均销量筛选请使用销量报表。")
        if key != "available" or not match[0].startswith("库存"):
            raise ValueError("存在未能完整识别的库存条件，请明确每项指标的数量或天数。")
    for atom in atoms:
        if not atom["unit"] and atom.end() < len(text) and text[atom.end()] in "件天年月元个周":
            raise ValueError("请核对指标和单位，覆盖及库龄用天，库存数量用件。")


def _ignorable_gap(gap):
    return not re.sub(r"[\s，,；;。的呢吗呀啊吧]", "", gap)


def _parenthesized_expression(text, atoms):
    tokens = [(atom.start(), atom.end(), "atom", atom[0]) for atom in atoms]
    tokens += [(match.start(), match.end(), "open" if match[0] == "(" else "close", match[0])
               for match in re.finditer(r"[()]", text)]
    tokens.sort()
    pieces, previous = [], None
    for start, end, kind, value in tokens:
        if previous:
            gap = text[previous[1]:start]
            needs_join = previous[2] in {"atom", "close"} and kind in {"atom", "open"}
            if needs_join:
                join_type = _joiner(gap)
                if join_type is None:
                    raise ValueError("条件括号或连接词不完整，请用“且”或“或”明确连接各项。")
                pieces.append(join_type)
            elif not _ignorable_gap(gap):
                raise ValueError("条件括号或连接词不完整，请用“且”或“或”明确连接各项。")
        pieces.append(value)
        previous = (start, end, kind, value)
    expression = "".join(pieces)
    _check_edge_connectors(text, tokens[0][0], tokens[-1][1])
    return expression, parse_expression(expression)


def _quantity_expression(text):
    """Parse all inventory predicates in one row scope into the shared condition engine."""
    atoms = _scan_atoms(text)
    if not atoms:
        if _COMPARATOR_NUMBER.search(text) or _INCOMPLETE_QUANTITY.search(text):
            raise ValueError("存在未能完整识别的数量条件，请明确指标、比较符和单位。")
        return None
    if "(" in text or ")" in text:
        _validate_residual(text, atoms)
        return _parenthesized_expression(text, atoms)
    chains, current, joiners = [], [atoms[0]], []
    for atom in atoms[1:]:
        join_type = _joiner(text[current[-1].end():atom.start()])
        if join_type is None:
            chains.append((current, joiners))
            current, joiners = [atom], []
            continue
        joiners.append(join_type)
        current.append(atom)
    chains.append((current, joiners))
    if len(chains) != 1:
        raise ValueError("库存条件被其他内容分隔，请用“且”或“或”明确连接各项。")
    atoms, joiners = chains[0]
    if len(set(joiners)) > 1:
        raise ValueError("条件同时包含“且”和“或”，请拆分说明或明确先后顺序。")
    _validate_residual(text, atoms)
    expression = atoms[0][0]
    for join_type, atom in zip(joiners, atoms[1:]):
        expression += join_type + atom[0]
    return expression, parse_expression(expression)


class _SlowMoving(TestValue):
    """A row-level indicator for the same three-valued engine as quantity tests."""
    def __init__(self):
        super().__init__("risk_tag", "=", Decimal(1))

    def check(self, row):
        tag = row.get("risk_tag")
        slow = None if tag is None else tag == "slow_moving_aging"
        return ConditionCheck(metric="滞销标记", unit="", operator=self.symbol, threshold=str(self.threshold),
                              actual=None if slow is None else str(int(slow)), matched=slow)


def inventory_expression(q):
    text = _rewrite_presence(_normalize_filter_text(q))
    # Product variants can have parentheses of their own before the filter.
    text = re.sub(rf"\((?:[黑白红蓝灰绿紫粉黄棕]色|藏青|\d+米)\)(?=的?(?:{_FIELD_ANY}))", "", text)
    slow = SLOW.search(text)
    if not slow or not ATOM.search(text):
        return _quantity_expression(text)
    # A joined risk term can be factored out of a homogeneous AND/OR chain.
    before, after = text[:slow.start()], text[slow.end():]
    left = _EDGE_PREFIX_CONNECTOR.search(before) if ATOM.search(before) else None
    right = _EDGE_SUFFIX_CONNECTOR.match(after) if ATOM.search(after) else None
    if SLOW.search(after) or not (left or right):
        raise ValueError("请用“且”或“或”连接滞销和数量条件。")
    join = _joiner((left or right)[0])
    if left and right and join != _joiner(right[0]):
        raise ValueError("条件同时包含“且”和“或”，请明确括号。")
    rest = before[:left.start()] + after if left else before + after[right.end():]
    label, quantity = _quantity_expression(rest)
    mixed = ("或" if join == "且" else "且") in quantity.instructions
    if mixed and (before.count("(") != before.count(")") or not label.startswith("(")
                  or not label.endswith(")")):
        raise ValueError("条件同时包含“且”和“或”，请明确括号。")
    if sum(isinstance(item, TestValue) for item in quantity.instructions) >= 12:
        raise ValueError("一次最多核对 12 个条件，请拆分查询。")
    return "滞销" + join + label, Expression((_SlowMoving(), *quantity.instructions, join))


def structured_inventory_filter(q):
    """Does the text contain an inventory predicate, possibly alongside a name?"""
    try:
        return inventory_expression(q) is not None
    except ValueError:
        return True


def filter_subject(q):
    """Keep the original product prefix (including variants), never the quantity clause."""
    text = _normalize_filter_text(q)
    atom = ATOM.search(text)
    presence = _PRESENCE.search(text)
    starts = [m.start() for m in (atom, presence, SLOW.search(text)) if m]
    if not starts:
        return ""
    prefix = text[:min(starts)].rstrip("的,。:")
    return re.sub(r"^(?:只看|只列|只要|仅看|筛选|筛出|列出|找出|满足)+", "", prefix)


def inspection_predicate(q):
    """Parse every quantity in a presence/absence filter, independent of list origin."""
    empty = dict(fields=[], zero=False, either=False, zero_fields=[], expression="", expression_fields=[])
    text = re.sub(r"\s+", "", q)
    if not (WHICH.search(text) or "有待检库存" in text or ATOM.search(text)
            or (SLOW.search(text) and _PRESENCE.search(text))):
        return empty
    parsed = inventory_expression(text)
    if not parsed:
        return empty
    label, expression = parsed
    labels = {key: name for name, key in HOLD_FIELDS.items()}
    fields, zero_fields = [], []
    tests = [item for item in expression.instructions if isinstance(item, TestValue)]
    for item in tests:
        if item.field in labels and labels[item.field] not in fields:
            fields.append(labels[item.field])
        if item.field in labels and item.symbol == "=" and item.threshold == 0:
            zero_fields.append(labels[item.field])
    return dict(
        fields=fields,
        zero=bool(fields) and all(name in zero_fields for name in fields),
        either="或" in expression.instructions,
        zero_fields=zero_fields,
        expression=label,
        expression_fields=sorted(expression.fields),
    )


def inspection_expression(rule):
    """Reuse the condition engine's three-valued AND/OR, including decisive False/True."""
    if rule.get("expression"):
        return inventory_expression(rule["expression"])
    zero_fields = rule.get("zero_fields", rule["fields"] if rule["zero"] else [])
    joiner = "或" if rule["either"] else "且"
    text = joiner.join(key + ("等于0件" if key in zero_fields else "大于0件") for key in rule["fields"])
    return text, parse_expression(text)


@dataclass
class Selection:
    rows: list
    heading: str
    notes: list[str]
    partial: bool


def _predicate(q):
    text = strip_display_suffix(q)
    if re.search("赶上|来得及|衔接|赶得上|断货前|售罄前", text) and not WHICH.search(text):
        return None
    if WHICH.search(text) or ATOM.search(text) or (SLOW.search(text) and _PRESENCE.search(text)):
        parsed = inventory_expression(text)
        if parsed:
            label, expression = parsed
            if "daily_sales_7d" in expression.fields:
                raise ValueError("日均销量筛选请使用销量报表。")
            return label, expression
    if SLOW.search(text):
        return "滞销", Expression((_SlowMoving(),))
    if STOCK_RISK.search(text) or (REVIEW.search(text) and (WHICH.search(text) or re.search("需要补货的|需要补充的", text))):
        if re.search(r"没有断货风险|无断货风险|不会断货|不需要补货|无需补货", text):
            return "现货覆盖至少 7 天", parse_expression("覆盖至少7天")
        return "现货覆盖不足 7 天", parse_expression("覆盖不足7天")
    if WHICH.search(text):
        if re.search(r"没有在途|无在途|没在途|在途(?:量|库存)?(?:为|是)?[零0]", text):
            return "在途量为零", parse_expression("在途=0件")
        if re.search(r"有在途|在途的|在途库存|正在运输|在途中|还在途", text):
            return "有在途库存", parse_expression("在途>0件")
        if re.search(r"没有库存|没库存|零库存|无库存|库存为零|已售罄", text):
            return "可用库存为零", parse_expression("可用库存=0件")
        if re.search(r"有库存|有现货|有可用库存", text):
            return "有可用库存", parse_expression("可用库存>0件")
    return None


def validate_filter(q):
    """Parse a collection filter before any inventory read; fallback rules may still apply."""
    _predicate(q)


def stock_candidate(row, expression):
    """Domestic stock has no coverage, but a different OR branch can still match."""
    if "cover_days" not in expression.fields or row.get("stock_pool") != "A_LOCAL":
        return row
    if len(expression.fields) == 1 or "或" not in expression.instructions:
        return None
    return dict(row, cover_days=None)


def select_stock(q, pairs):
    rule = _predicate(q)
    if not rule:
        return None
    label, expression = rule
    needs_cover = "cover_days" in expression.fields
    selected, unknown, eligible = [], 0, 0
    for store, row in pairs:
        row = stock_candidate(row, expression)
        if row is None:
            continue
        eligible += 1
        result, _ = expression.evaluate(row)
        if result is None:
            unknown += 1
        elif result:
            selected.append((store, row))
    if needs_cover:
        selected.sort(key=lambda pair: (pair[1].get("cover_days") is None, pair[1].get("cover_days")))
    codes = list(dict.fromkeys(row["sku_code"] for _, row in selected))
    notes = []
    if not pairs:
        heading = "所选范围未查到库存记录，无法核实筛选条件。"
    elif not eligible:
        heading = f"本次仅查到国内中转仓，不计算销售覆盖天数，无法判断断货风险（筛选条件为{label}）。"
    elif eligible == unknown:
        heading = f"缺少有效数据，无法判断哪些商品符合“{label}”。"
    elif not selected and unknown:
        heading = f"已核实记录未发现符合“{label}”的商品，仍有记录无法判断。"
    elif not selected:
        heading = f"可核对的记录中，未发现符合“{label}”的商品（无匹配）。"
    else:
        heading = f"{len(codes)} 款商品符合“{label}”，共 {len(selected)} 条分仓记录。"
        if label == "现货覆盖不足 7 天":
            heading = f"{len(codes)} 款商品有断货风险，现货覆盖不足 7 天。"
            notes.append("仅列出有风险的分仓，按可售天数从短到长排列。")
    if 0 < unknown < eligible:
        notes.append(f"{unknown} 条记录缺少筛选数据，未计入结果。")
    return Selection(selected, heading, notes, bool(unknown or not eligible))
