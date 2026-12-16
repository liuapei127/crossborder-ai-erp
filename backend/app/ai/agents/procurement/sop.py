"""Procurement references stay separate from both the model prompt and the purchase plan."""
import logging
import re

from app.ai.rag import library
from app.ai.schemas import EvidenceItem

log = logging.getLogger(__name__)
TOPICS = {
    "采购审批": ("补货建议 转采购单 采购审批 提交审批", r"审批|提交审核|驳回", r"采购|补货"),
    "调拨与签收": ("头程 调拨 FBA 发货计划 签收", r"调拨|锁定|发货计划|签收", r"头程|FBA|调拨"),
    "收货异常": ("采购收货异常处理 实收差异 质检 入库", r"实收|超收|少发|差异|质检", r"采购|补货|供应商"),
}


def _excerpt(hit, topic):
    _, match, domain = TOPICS[topic]
    if hit["source_file"] != "业务流程.md" and not hit["chunk_id"].startswith("kb_"):
        return None
    if not re.search(domain, hit["source_file"] + hit["heading"] + hit["snippet"], re.I):
        return None
    # Search snippets can truncate a sentence and append a neighbouring chunk.
    text = hit["snippet"].split("\n[", 1)[0]
    if hit["source_file"] == "业务流程.md":
        text = next((c.content for c in library.hybrid_rag.chunks if c.chunk_id == hit["chunk_id"]), text)
    for raw in text.splitlines():
        line = re.sub(r"^\s*(?:\d+\.|[-*])\s*", "", raw).replace("**", "").replace("\x60", "").strip()
        if (12 <= len(line) <= 230 and re.search(match, line) and line.endswith(("。", "！", "!", "."))
                and not re.search(r"^#|→|-->|[|]|://|生活类比|一句话目标|流程类型|参与角色|触发条件", line)):
            return line
    return None


def lookup(user, plan, question):
    topics = ["采购审批"]
    if re.search("异常|少发|少收|超收|差异|质检|拒收", question):
        topics.insert(0, "收货异常")
    elif plan["transfer_alert"] or re.search("头程|调拨|签收|转运", question):
        topics.insert(0, "调拨与签收")
    try:
        results = {topic: library.search_library(TOPICS[topic][0], user, top_k=10, include_stale=True)
                   for topic in topics}
        citations = []
        stale = False
        for topic, raw in results.items():
            result = library.recheck_hits(raw, user)
            stale |= bool(result.get("stale"))
            # Prefer current role-visible SOPs. A stored revision alone never proves approval.
            for hit in sorted(result["hits"], key=lambda h: not h["chunk_id"].startswith("kb_")):
                excerpt = _excerpt(hit, topic)
                status = hit.get("document_status") or "内置演示手册"
                if not excerpt or "草稿" in status or any(e.source_id == hit["chunk_id"] for e in citations):
                    continue
                citations.append(EvidenceItem(source_type="rag_document", source_id=hit["chunk_id"],
                    evidence_id=f"SOP{len(citations) + 1}", metric=topic, value=excerpt,
                    heading=hit["heading"], document_version=hit.get("document_version"),
                    document_status=status, calculation_note=hit["source_file"]))
                break
        note = ("未检索到可确认生效的授权条款，以下仅供流程参考，草稿已排除。" if citations else
                "未检索到可引用的授权采购条款，请向业务负责人核实。")
        if stale:
            note += "已排除版本或可见范围发生变化的资料。"
        return {"topics": topics, "note": note, "status": "reference" if citations else "missing",
                "backends": sorted({r.get("rag_backend", "unknown") for r in results.values()})}, citations
    except PermissionError:
        raise
    except Exception as exc:
        log.warning("Agent 12 SOP lookup unavailable (%s)", type(exc).__name__)
        return {"topics": topics, "status": "unavailable", "backends": [],
                "note": "采购知识库暂不可用，审批及例外处理请人工核实。"}, []
