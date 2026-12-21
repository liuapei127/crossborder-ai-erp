"""Parse a small analytical SQL dialect. Never execute model text or use it as a SQL identifier."""
import re
from decimal import Decimal
from operator import eq, ge, gt, le, lt

from sqlalchemy import func, select
from sqlglot import exp, parse
from sqlglot.errors import SqlglotError

from .sql_views import DIMENSIONS, View


MAX_ROWS = 50
AGGREGATES = {exp.Sum: (func.sum, ""), exp.Min: (func.min, "最低"), exp.Max: (func.max, "最高"),
              exp.Avg: (func.avg, "平均")}
COMPARISONS = {exp.EQ: eq, exp.LT: lt, exp.LTE: le, exp.GT: gt, exp.GTE: ge}
NODES = {exp.Select, exp.From, exp.Table, exp.Identifier, exp.Column, exp.Alias, exp.Group, exp.Order,
         exp.Ordered, exp.Limit, exp.Literal, exp.Having, exp.And, exp.Neg, *AGGREGATES, *COMPARISONS}


def require(ok):
    if not ok:
        raise ValueError("未执行查询。仅支持单表分组统计、汇总后筛选和排序，请简化问题。")


def parse_sql(sql: str, view: View):
    require(0 < len(sql) <= 1400 and sql.count("(") <= 15 and not re.search(r";|--|#|/\*|\\", sql))
    try:
        trees = parse(sql, read="mysql")
    except (SqlglotError, RecursionError, ValueError):
        raise ValueError("生成的 SQL 未通过语法校验，未查询数据。") from None
    require(len(trees) == 1 and isinstance(trees[0], exp.Select))
    tree = trees[0]
    nodes = list(tree.walk())
    require(len(nodes) <= 100 and all(type(n) in NODES and not n.comments for n in nodes))
    require(sum(isinstance(n, exp.Select) for n in nodes) == 1)
    require(all(k in {"expressions", "from_", "group", "order", "limit", "having"}
                for k, v in tree.args.items() if v is not None))
    source = tree.args.get("from_")
    require(source and isinstance(source.this, exp.Table) and set(source.this.args) <= {"this", "db", "catalog"}
            and not source.this.db and not source.this.catalog)
    if source.this.name.lower() != view.name:
        raise PermissionError("查询超出本次授权数据集。")
    for col in tree.find_all(exp.Column):
        require(not col.table and not col.db and not col.catalog and isinstance(col.this, exp.Identifier))
    for ident in tree.find_all(exp.Identifier):
        require(re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]{0,39}", ident.name))
    return tree


def compile_query(sql: str, view: View, source):
    tree = parse_sql(sql, view)
    fields, labels, aliases, dimensions = {}, {}, {}, []
    require(1 <= len(tree.expressions) <= 9)

    def key(expr):
        if isinstance(expr, exp.Column):
            return expr.name.lower()
        require(type(expr) in AGGREGATES and isinstance(expr.this, exp.Column))
        metric = expr.this.name.lower()
        if metric not in view.measures:
            raise PermissionError("该指标不在授权查询范围内。")
        require(type(expr) == exp.Sum or view.name == "inventory")
        return expr.key + "_" + metric

    for item in tree.expressions:
        expr = item.unalias()
        name = key(expr)
        require(name not in fields)
        if isinstance(expr, exp.Column):
            if name not in view.dimensions:
                raise PermissionError("该字段不在授权查询范围内。")
            fields[name], labels[name] = source.c[name], DIMENSIONS[name]
            dimensions.append(name)
        else:
            agg, label = AGGREGATES[type(expr)]
            metric = expr.this.name.lower()
            fields[name], labels[name] = agg(source.c[metric]), label + view.measures[metric]
        if item.alias:
            alias = item.alias.lower()
            require(alias not in aliases and alias not in view.dimensions and alias not in view.measures)
            aliases[alias] = name
    require(len(fields) > len(dimensions))
    group = tree.args.get("group")
    groups = group.expressions if group else []
    grouped = {g.name.lower() for g in groups}
    require(all(isinstance(g, exp.Column) for g in groups) and
            set(dimensions) <= grouped <= set(dimensions).union(view.required))
    # Mandatory group keys are added by the server even if the generator omits them.
    for name in view.required:
        if name not in dimensions:
            dimensions.append(name)
            fields[name], labels[name] = source.c[name], DIMENSIONS[name]

    def resolve(expr):
        name = key(expr)
        name = aliases.get(name, name)
        require(name in fields)
        return name

    def condition(expr):
        if isinstance(expr, exp.And):
            return condition(expr.left) & condition(expr.right)
        require(type(expr) in COMPARISONS)
        name = resolve(expr.left)
        rhs = expr.right
        negative = isinstance(rhs, exp.Neg)
        if negative:
            rhs = rhs.this
        require(name not in dimensions and isinstance(rhs, exp.Literal) and not rhs.is_string
                and re.fullmatch(r"\d{1,12}(?:\.\d{1,4})?", rhs.this))
        return COMPARISONS[type(expr)](fields[name], Decimal(rhs.this) * (-1 if negative else 1))

    columns = dimensions + [k for k in fields if k not in dimensions]
    stmt = select(*(fields[k].label(k) for k in columns)).select_from(source)
    if dimensions:
        stmt = stmt.group_by(*(fields[k] for k in dimensions))
    having = tree.args.get("having")
    if having:
        stmt = stmt.having(condition(having.this))
    order = tree.args.get("order")
    sort = []
    for item in order.expressions if order else []:
        col = fields[resolve(item.this)]
        sort.append(col.desc() if item.args.get("desc") else col.asc())
    limit = tree.args.get("limit")
    if limit:
        n = limit.expression
        require(isinstance(n, exp.Literal) and not n.is_string and re.fullmatch(r"\d{1,2}", n.this)
                and 1 <= int(n.this) <= MAX_ROWS and sort)
        limit = int(n.this)
    # Separate rankings for each mandatory partition, never rank USD against GBP.
    sort.extend(fields[k] for k in dimensions)
    partition = [fields[k] for k in view.required]
    if limit and partition:
        rank = func.row_number().over(partition_by=partition, order_by=sort).label("position")
        ranked = stmt.add_columns(rank).subquery()
        stmt = select(*(ranked.c[k] for k in columns)).where(ranked.c.position <= limit).order_by(
            *(ranked.c[k] for k in view.required), ranked.c.position)
    elif order and isinstance(order.expressions[0].this, exp.Column) and order.expressions[0].this.name.lower() == "day":
        # Dates are comparable across currencies. Amount rankings stay partitioned.
        stmt = stmt.order_by(sort[0], *partition, *sort[1:])
    else:
        stmt = stmt.order_by(*partition, *sort)
    cap = limit if limit and not partition else MAX_ROWS + 1
    stmt = stmt.limit(cap).prefix_with("/*+ MAX_EXECUTION_TIME(2500) */", dialect="mysql")
    return stmt, [labels[k] for k in columns], tree.sql(dialect="mysql", pretty=True)
