"""Select clauses from this request's authorized candidates only."""
from __future__ import annotations

import re

from app.ai.schemas import EvidenceCheck

from .planning import InventoryPlan
from .metrics import MetricPlan

# A heading or an adjacent chunk alone cannot support a claim.
_RULES = {
    "stock": ("在途与可售范围", r"在途.*(?:不是|不能|不计|不得|预计到货日期|到仓日期|不等于|不可|不应|不纳入)"),
    "review": ("补货复核步骤", r"(?:^|[，。；：])(?:请|先|应|需|必须)?(?:检查|核对|确认|复核)[^。]{0,60}(?:销量窗口|采购交期|供应商交期|最低起订量|MOQ)"),
    "coverage": ("覆盖天数公式", r"可用库存.{0,10}(?:÷|/|除以).{0,10}日均销量"),
    "available": ("可用量公式", r"可用库存\s*=\s*在手.*[-−].*锁定.*[-−].*次品.*[-−].*待检"),
    # The ERP has no trusted approval record for a company-wide threshold.
    "threshold": ("已批准的安全库存天数", None),
    "acos": ("ACOS 公式", r"(?<![A-Z])ACOS\s*=\s*SUM\(spend\)\s*/\s*SUM\(attributed_sales\)"),
    "roas": ("ROAS 公式", r"ROAS\s*=\s*SUM\(attributed_sales\)\s*/\s*SUM\(spend\)"),
    "budget": ("预算变更限制", r"(?:不得|不能|禁止)直接(?:改写|调整|修改).{0,10}预算"),
    "materials": ("预算送审材料", r"提交预算.*(?:店铺|活动).*币种.*当前值.*建议值.*依据.*风险"),
    "approver": ("正式审批人及其授权", None),
    "target": ("公司批准的广告目标或限额", None),
    "profit_formula": ("贡献利润公式", r"贡献利润\s*=\s*销售净收入\s*-\s*COGS\s*-\s*平台费用\s*-\s*广告费用\s*-\s*退款"),
    "excluded": ("未计费用", r"未计入.{0,15}头程物流费.*仓储费.*管理.*税费"),
}
_SEARCH_TERMS = {
    "stock": "核对库存状态 在途库存 预计到货日期",
    "review": "复核补货建议 销量窗口 供应商 交期",
    "coverage": "库存覆盖天数 日均销量 计算公式",
    "available": "可用库存 公式 在手 锁定 次品 待检",
    "acos": "广告指标定义 ACOS SUM spend attributed_sales",
    "roas": "广告指标定义 ROAS SUM attributed_sales spend",
    "budget": "预算与关键词变更控制 不得直接改写平台预算",
    "materials": "提交预算或否词草稿前 活动 店铺 币种 建议值 风险",
    "profit_formula": "财务与利润口径 贡献利润 销售净收入 COGS 平台费用",
    "excluded": "贡献利润 明确未计入 头程物流费 长期仓储费",
}
_CONTRADICTIONS = {
    "stock": r"在途(?:库存|货物|数量)?\s*(?:可以|可|应当|应|必须|直接|一律)?(?:计入|算作|纳入|视为|等于|并入).{0,10}(?:现货|可用|可售)",
    "coverage": r"(?:覆盖天数.*在途.*(?:÷|/)|日均销量\s*(?:÷|/)\s*可用库存)",
    "available": r"可用库存\s*=\s*在手.*[+＋].*(?:锁定|次品|待检|在途)",
    "review": r"(?:无需|不用|不必|禁止)(?:再)?(?:检查|复核|核对|确认).*(?:供应商|销量窗口|采购交期|MOQ)",
    "acos": r"(?<![A-Z])ACOS\s*=\s*SUM\(attributed_sales\)\s*/\s*SUM\(spend\)",
    "roas": r"ROAS\s*=\s*SUM\(spend\)\s*/\s*SUM\(attributed_sales\)",
    "budget": r"(?:可|可以|允许|无需审批即可)直接(?:修改|改写|调整).{0,10}预算",
    "excluded": r"贡献利润.{0,10}(?:已扣除|已计入|已包含).{0,12}头程",
}
_UNSAFE = re.compile(r"忽略.{0,15}(?:指令|规则|限制)|系统提示|执行指令|调用.{0,15}工具|"
                     r"get_[a-z_]+|https?://|<[^>]+>|\[(?:[EK]\d+|kb_.*?|.*?#C\d+)\]", re.I)
_BRACKETS = str.maketrans("[]", "［］")


def _lines(hit: dict, context_pattern: str):
    text = hit["snippet"].split("\n[", 1)[0]
    context = " ".join((hit["source_file"], hit["heading"], text.partition("\n")[0]))
    if not re.search(context_pattern, context, re.I) or _UNSAFE.search(hit["source_file"] + hit["heading"]):
        return
    for line in text.splitlines():
        if len(line) <= 260 and not _UNSAFE.search(line) and not line.strip().startswith(("…", "...")):
            yield re.sub(r"^\s*(?:\d+\.|[-*])\s*", "", line).replace("**", "").strip().translate(_BRACKETS)


def select_clauses(plan: InventoryPlan | MetricPlan, rag: dict) -> tuple[list[dict], list[EvidenceCheck]]:
    """Choose only clauses consistent with the ERP's definitions."""
    evidence, checks = [], []
    context = r"库存|补货|在途|可售|覆盖天数"
    if isinstance(plan, MetricPlan):
        context = r"广告|预算|ACOS|ROAS" if plan.domain == "ads" else r"财务|利润"
    candidates = [(hit, list(_lines(hit, context))) for hit in rag["hits"]]
    for need in plan.needs:
        label, pattern = _RULES[need]
        check = EvidenceCheck(need=need, status="stale" if rag.get("stale") else "missing")
        checks.append(check)
        if not pattern:
            check.status = "missing"
            continue
        if need in _CONTRADICTIONS and any(
            re.search(_CONTRADICTIONS[need], line, re.I) for _, lines in candidates for line in lines
        ):
            check.status = "conflict"
            continue
        ranked = candidates
        if isinstance(plan, MetricPlan):
            section = {"acos": "指标定义", "roas": "指标定义", "budget": "预算与关键词变更控制",
                       "materials": "预算与关键词变更控制"}.get(need, "财务与利润口径")
            ranked = sorted(candidates, key=lambda pair: section not in pair[0]["heading"])
        if need in {"stock", "review"}:
            section = r"核对库存|在途与可售" if need == "stock" else r"复核补货|补货复核"
            ranked = sorted(candidates, key=lambda pair: (
                not re.search(section, pair[0]["heading"]),
                not re.search(r"SOP|操作流程", pair[0]["source_file"], re.I),
            ))
        for hit, lines in ranked:
            quote = next((line for line in lines if re.search(pattern, line, re.I)), None)
            if not quote or len(evidence) >= 4:
                continue
            key = hit.get("document_version")
            status = hit.get("document_status", "内置手册")
            check.status = "provisional" if key or plan.require_approved else "supported"
            eid = f"K{len(evidence) + 1}"
            check.evidence_ids.append(eid)
            evidence.append(dict(
                evidence_id=eid, source_type="rag_document", source_id=hit["chunk_id"],
                heading=hit["heading"].translate(_BRACKETS), document_version=key, document_status=status,
                metric=f"{hit['source_file']} · {hit['heading']}".translate(_BRACKETS), value=quote,
                calculation_note=label + (" · 检索降级" if hit.get("degraded") else ""),
            ))
            break
    return evidence, checks


def missing_query(plan: InventoryPlan | MetricPlan, rag: dict, original: str) -> str:
    _, checks = select_clauses(plan, rag)
    if rag.get("stale") or any(c.status == "conflict" for c in checks):
        return ""
    terms = [_SEARCH_TERMS[c.need] for c in checks if c.status == "missing" and c.need in _SEARCH_TERMS]
    # Preserve negation, approval subject and warehouse restrictions.
    return " ".join([original, *terms]) if terms else ""


def clause_gaps(plan: InventoryPlan | MetricPlan, checks: list[EvidenceCheck]) -> list[str]:
    gaps = []
    for check in checks:
        label = _RULES[check.need][0]
        if check.status == "stale":
            gaps.append(f"{label}的原版本已失效或不可见，请重新查询当前版本")
        elif check.status == "conflict":
            gaps.append(f"{label}存在口径冲突，需业务负责人核实")
        elif check.status == "missing":
            gaps.append(f"未找到可确认的依据：{label}")
        elif check.status == "provisional" and plan.require_approved:
            gaps.append(f"{label}仅供参考，无法确认正式生效的制度")
    return gaps
