"""Parse the user's inventory predicates locally. Only typed, scoped values enter comparisons."""

from __future__ import annotations

import operator
import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from app.ai.schemas import ConditionCheck, ConditionReport

# Unit and display label belong to the field, never to a model-generated argument.
FIELDS = {
    "available": ("件", "可用库存", r"可用库存量?|可用数量|可用量?|可售库存量?|可售量?|库存量?"),
    "cover_days": (
        "天",
        "覆盖天数",
        r"(?:库存|现货|可售|可用库存)?覆盖(?:天数|期)?|可售天数|还能卖|能卖|能撑",
    ),
    "inbound": ("件", "在途量", r"在途(?:库存量?|数量|件数|量)?"),
    "on_hand": ("件", "在库量", r"在库(?:数量|量)?|现存量|账面库存"),
    "reserved": ("件", "预留量", r"(?:已)?预留(?:库存|数量|量)?"),
    "damaged": ("件", "次品", r"次品(?:库存|数量|量)?"),
    "inspection_hold": ("件", "待检量", r"待检(?:库存|数量|量)?"),
    "avg_age_days": ("天", "平均库龄", r"(?:平均)?库龄"),
    "daily_sales_7d": ("件", "近7天日均销量", r"(?:近(?:7|七)天)?日均销量?"),
}
OPS = {
    "<": (operator.lt, "不足 低于 不到 少于 小于 未满 <"),
    "≤": (operator.le, "不超过 至多 最多 不大于 小于等于 不高于 <= ≤"),
    ">": (operator.gt, "大于 超过 高于 多于 >"),
    "≥": (operator.ge, "至少 不低于 大于等于 不少于 达到 >= ≥"),
    "=": (operator.eq, "等于 恰好为 为 是 == ="),
    "≠": (operator.ne, "不等于 不为 != ≠"),
}
ALIASES = {name: key for key, (_, words) in OPS.items() for name in words.split()}
OP = "|".join(map(re.escape, sorted(ALIASES, key=len, reverse=True)))
METRIC = "|".join(f"(?P<{k}>{v[2]})" for k, v in FIELDS.items() if k != "available")
METRIC += f"|(?P<available>{FIELDS['available'][2]})"
ATOM = re.compile(
    rf"(?:(?:{METRIC})的?)?(?P<cmp>{OP})(?P<n>\d{{1,10}}(?:\.\d{{1,4}})?|[零一二两三四五六七八九十]{{1,3}})(?P<unit>件|天)?"
)
IF = re.compile(r"如果|假如|若是?|只有|一旦|当(?!前|天|日|月)")
THEN = re.compile(r"那么|就|才|(?<!否)则|再(?=查|看|算|测算)|时(?=[，, ]*(?:查|看|算|测算|建议))")
OTHERWISE = re.compile(r"否则|不然|要不然")
NO_ACTION = re.compile(
    r"(?:就|则)?(?:不用|无需|不必|不再|不|不要)(?:再)?(?:做|查|执行|测算|计算|看|进行)?(?:补货|补货测算|查询|处理|任何操作)?|跳过|结束|仅显示库存|只显示库存"
)
TRIM = " \t\n,，。；;？?!！:："


def condition_in(q):
    stock = re.search(r"库存|可用|可售|覆盖|补货|在途|库龄|待检|预留|日均销量", q)
    if not stock:
        return False
    # Natural-language multi-part diagnosis like "库存够不够？如果要补，补多少？" has no numeric predicate.
    if (
        re.search(r"如果(?:要|需要|准备)?补(?:货)?[，,\s]*补多少", q)
        and not ATOM.search(q)
        and not OTHERWISE.search(q)
    ):
        return False
    return bool(
        (
            IF.search(q)
            and (THEN.search(q) or OTHERWISE.search(q) or re.search(r"测算|补多少|建议补货|[，,]查", q))
        )
        or (
            (re.search(r"就|则|才|那么", q) or OTHERWISE.search(q))
            and re.search(rf"(?:{OP})\s*[\d零一二两三四五六七八九十]", q)
        )
    )


def _number(token):
    digits = "零一二三四五六七八九"
    token = token.replace("两", "二")
    if token[0].isdigit():
        return Decimal(token)
    if not re.fullmatch(r"[一二三四五六七八九]?十[一二三四五六七八九]?|[零一二三四五六七八九]", token):
        raise ValueError("请用阿拉伯数字写明阈值。")
    if "十" in token:
        tens, ones = token.split("十")
        return Decimal(10 * digits.index(tens or "一") + digits.index(ones or "零"))
    return Decimal(digits.index(token))


@dataclass(frozen=True)
class TestValue:
    field: str
    symbol: str
    threshold: Decimal

    def check(self, row):
        unit, label, _ = FIELDS[self.field]
        raw = row.get(self.field)
        try:
            value = Decimal(str(raw))
        except InvalidOperation:
            value = None
        known = value is not None and value.is_finite()
        return ConditionCheck(
            metric=label,
            unit=unit,
            operator=self.symbol,
            threshold=str(self.threshold),
            actual=str(value) if known else None,
            matched=OPS[self.symbol][0](value, self.threshold) if known else None,
        )


@dataclass(frozen=True)
class Expression:
    # Postfix instructions preserve grouping without executing user code.
    instructions: tuple[TestValue | str, ...]

    @property
    def fields(self):
        return {item.field for item in self.instructions if isinstance(item, TestValue)}

    def evaluate(self, row):
        values, checks = [], []
        for item in self.instructions:
            if isinstance(item, TestValue):
                check = item.check(row)
                checks.append(check)
                values.append(check.matched)
            else:
                left, right = values[-2:]
                decisive = item == "或"
                # For AND a single false is decisive. For OR a single true is decisive.
                if decisive in (left, right):
                    value = decisive
                elif None in (left, right):
                    value = None
                else:
                    value = not decisive
                values[-2:] = [value]
        return values[0], checks


def parse_expression(text):
    s = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))
    s = re.sub(r",?(?:并且|而且|同时|以及|和|且|并|&&|AND)", "且", s, flags=re.IGNORECASE)
    s = re.sub(r",?(?:或者|或是|或|\|\||OR)", "或", s, flags=re.IGNORECASE)
    s = re.sub(r"(?:没有|无)(在途|待检|预留|次品)(?:库存|量)?(?=[且或)]|$)", r"\1=0件", s)
    s = re.sub(r"(在途|待检|预留|次品)(?:库存|量)?(?:为零|为0|是零)(?=[且或)]|$)", r"\1=0件", s)
    stack, result = [], []
    expect_atom = True
    pos = count = 0
    last_field = None
    while pos < len(s):
        ch = s[pos]
        if expect_atom and ch == "(":
            stack.append(ch)
        elif expect_atom:
            atom = ATOM.match(s, pos)
            if not atom:
                raise ValueError("无法完整识别条件，请使用“覆盖不足7天且可用库存低于20件”这样的写法。")
            field = next((k for k in FIELDS if atom[k]), None)
            unit = atom["unit"]
            if not field and last_field and (not unit or FIELDS[last_field][0] == unit):
                field = last_field
            if not field:
                field = {"天": "cover_days", "件": "available"}.get(unit)
            if not field or (unit and FIELDS[field][0] != unit):
                raise ValueError("请核对指标和单位，覆盖及库龄用天，库存数量用件。")
            count += 1
            last_field = field
            if count > 12:
                raise ValueError("一次最多核对 12 个条件，请拆分查询。")
            result.append(TestValue(field, ALIASES[atom["cmp"]], _number(atom["n"])))
            pos = atom.end()
            expect_atom = False
            continue
        elif ch == ")":
            while stack and stack[-1] != "(":
                result.append(stack.pop())
            if not stack:
                raise ValueError("条件括号不匹配。")
            stack.pop()
        elif ch in "且或":
            while stack and stack[-1] != "(" and (ch == "或" or stack[-1] == "且"):
                result.append(stack.pop())
            stack.append(ch)
            expect_atom = True
        else:
            raise ValueError("条件有未识别的部分，请用“且”或“或”明确连接各项。")
        pos += 1
    if expect_atom or "(" in stack:
        raise ValueError("请补全条件和括号。")
    return Expression(tuple(result + stack[::-1]))


@dataclass(frozen=True)
class Rule:
    scope: str
    text: str
    expression: Expression
    yes: str
    no: str

    def branch(self, quote):
        yes, no = quote in self.yes, quote in self.no
        if yes == no:
            raise ValueError("请明确条件成立和不成立时分别要查什么。")
        return yes

    def evaluate(self, rows):
        if len(rows) != 1:
            raise ValueError("没有唯一的库存记录，请明确商品和仓库后再判断。")
        row = rows[0]
        matched, checks = self.expression.evaluate(row)
        return ConditionReport(
            subject=f"{row['sku_code']} · {row['warehouse_code']}",
            expression=self.text,
            checks=checks,
            matched=matched,
        )


def parse_rule(q):
    if not condition_in(q):
        return None
    clauses = OTHERWISE.split(q)
    if len(clauses) > 2:
        raise ValueError("请一次查询一个条件组和一个“否则”分支。")
    head = clauses[0]
    no = clauses[1].strip(TRIM) if len(clauses) > 1 else ""
    marker = IF.search(head)
    prefix = head[: marker.start()] if marker else ""
    rest = head[marker.end() :] if marker else head
    split = THEN.search(rest)
    if not split:
        split = re.search(r"[,，](?=\s*(?:请|帮我|查|看|算|测算|建议))", rest)
    if not split:
        raise ValueError("请用“如果…就…”分开判断条件和后续查询。")
    raw = rest[: split.start()].strip(TRIM).removesuffix("时").strip(TRIM)
    yes = rest[split.end() :].strip(TRIM)
    if not yes or (len(clauses) > 1 and not no) or IF.search(yes) or IF.search(no):
        raise ValueError("请明确条件成立后的查询和可选的“否则”查询。")
    # Bind an explicit product and warehouse before the first comparison, including “如果A100美国仓…”.
    scope = re.match(
        r"(?:请|帮我|查一下|查|看看|看|在(?!途|库)|的|当前|现有|[，, ]|(?:SKU-)?A\d{3}|美国仓|英国仓|深圳仓|美西仓|FBA|美国站|英国站)+",
        raw,
        re.IGNORECASE,
    )
    if scope:
        prefix += raw[: scope.end()]
        raw = raw[scope.end() :].strip(TRIM)
    if not marker and re.match(r"库存[，,]", raw):
        prefix += "库存"
        raw = raw[3:].strip(TRIM)
    if NO_ACTION.fullmatch(no):
        no = ""
    if NO_ACTION.fullmatch(yes):
        raise ValueError("请把需要执行的查询写在“就”之后。")
    return Rule(prefix.strip(TRIM), raw, parse_expression(raw), yes, no)
