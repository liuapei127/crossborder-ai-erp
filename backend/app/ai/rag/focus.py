"""Align manual searches to sections. Only quote lines from revalidated, visible hits."""
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Focus:
    topic: str
    headings: str
    signals: tuple[str, ...]


def topic(query):
    """Expand business vocabulary, never supply a document identifier or a conclusion."""
    q = re.sub(r"\s+", "", query)
    if not re.search(r"手册|知识库|规范|制度|SOP|指南|质检状态", q, re.I):
        return None
    if re.search("退货|退件|售后|寄回", q):
        if re.search("上架|损坏|破损|库存|质检|入库|签收", q) and not re.search("照片|建单|创建退货|退款完成", q):
            return Focus("退货与售后", "收货与质量检查", ("次品不得|次品.*不计|待检.*不得", "质检.*损坏品", "实收日期|库存过账"))
        if re.search("照片|建单|创建退货|退货单", q):
            return Focus("退货与售后", "受理与建单 记录字段与证据", ("退货单号.*照片|原始.*证据", "平台订单号", "原因类别"))
        if "退款" in q:
            return Focus("退货与售后", "退款与结案", ("库存状态以|退款.*不同步骤", "原始凭证"))
        if re.search("时限|承诺", q):
            return Focus("退货与售后", "处理时限与客户沟通", ("不得承诺|不设统一天数", "升级至"))
    if re.search("广告|投放|关键词|竞价", q):
        if re.search("点击|成交|否定|停投", q):
            return Focus("广告指标", "每日周期诊断步骤 常见风险", ("小样本|样本不足", "归因销售额尚未|数据延迟", "点击高而转化低"))
        if re.search("调整|审批|审核|改预算", q):
            return Focus("广告指标", "预算与关键词变更控制", ("提交预算|草稿前", "有权限的审批人", "人工审批"))
        return Focus("广告", "指标定义 ACOS ROAS", ("聚合.*分|先按.*聚合", "币种不可|币种不能", "广告花费占|ACOS ="))
    if re.search("ASIN|MSKU|FNSKU", q, re.I):
        return Focus("业务术语", "商品与平台标识", ("ASIN.*不等于", "Listing.*映射|核对店铺", "内部.*SKU|SKU.*内部"))
    if re.search("付款|发票|出纳", q):
        if re.search("不一致|不符|差异", q):
            return Focus("采购审批", "异常与升级 付款前核对清单", ("暂停争议|暂停付款", "订单.*发票", "差异.*证据"))
        if re.search("谁|同一|兼任|同时做|自己批", q):
            return Focus("采购审批", "建议职责划分", ("审批人.*独立", "财务审核人员", "付款执行人|出纳"))
        return Focus("采购审批", "付款前核对清单", ("订单.*发票", "采购单.*审批记录", "收款账户"))
    if re.search("收货|质检|到货|待检", q) and not re.search("到仓日|在途", q):
        return Focus("库存与补货", "收货 质检与入库", ("部分到货" if re.search("分.*次|每批", q) else "不得.*可用库存", "质检结果", "过账.*唯一"))
    if re.search("补货|库存", q):
        if re.search("日期.*空|不确定|缺少|没有预计|未知|缺失", q):
            return Focus("库存与补货", "复核补货建议 缺 ETA", ("缺 ETA|缺失值", "预计到货"))
        if re.search("转.*采购|转单|谁", q):
            return Focus("库存与补货", "复核补货建议 转采购单与审批", ("采购/计划人员|采购人员核对", "核对 SKU", "审批人检查"))
        return Focus("库存与补货", "核对库存状态 复核补货建议", ("供给|扣减|扣除|可用库存 =", "采购在途|在途数量", "MOQ.*交期"))
    return None


def _line_score(line, signal):
    return bool(re.search(signal, line, re.I))


def require_subject(query, hits):
    # An unrelated document's "draft" banner cannot substantiate an allowance.
    if not re.search("正式|生效|公司规定", query):
        return hits
    topics = re.findall(r"餐补|住宿|酒店|夜班|交通补贴|差旅|年假|考勤|加班费", query)
    if not topics:
        return hits
    return [h for h in hits if any(t in h["heading"] + h["snippet"] for t in topics)]


def rank(hits, focus):
    if not focus:
        return hits[:4]

    def score(hit):
        header = hit.get("heading", "")
        body = hit["snippet"].split("\n[")[0]
        matches = sum(_line_score(body, term) for term in focus.signals)
        return (matches > 0, focus.topic in hit["source_file"], matches,
                sum(token in header for token in focus.headings.split()))
    ordered = sorted(hits, key=score, reverse=True)
    return ordered[:4]


def quotes(query, hits):
    focus = topic(query)
    if not focus:
        return ""
    lines, seen = [], set()
    for pattern in focus.signals:
        for hit in hits[:4]:
            body = hit["snippet"].split("\n[")[0]
            if not body or any(mark in body for mark in ("~~~", chr(96)*3)):
                continue
            text = next((s.strip() for s in body.splitlines() if 6 <= len(s.strip()) <= 210
                         and not s.strip().startswith(("#", "|", ">"))
                         and s.strip().endswith(("。", "！", "？", chr(96)))
                         and _line_score(s, pattern)), None)
            if text and text not in seen:
                seen.add(text)
                label = hit.get("document_status") or "参考原文"
                lines.append(f"{label} [{hit['chunk_id']}]：{text.replace('[','［').replace(']','］')}")
                break
    return "\n\n".join(lines) + "\n\n" if lines else ""
