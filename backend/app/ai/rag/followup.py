"""Resolve short knowledge follow-ups without consulting conversation state."""

import re


# Match the whole utterance so a leading 那 cannot hide a new subject, SKU or date.
_PREFIX = r"(?:那么?[,，]?)?(?:(?:它们?|这个|这种情况|这类|这些)[,，]?)?"
_RULES = (
    (
        r"退货(?!率)|退回|退件|寄回|售后|质检|次品|待检|入库|库存(?!周转率)|收货",
        r"(?:(?:破损|损坏|完好|坏了|不合格)的?|次品|良品|待检品)(?:呢|怎么办|怎么处理)"
        r"|还?(?:能不能|能|可以|可不可以)(?:重新|再次|再)?(?:卖|销售|上架|入库|出库|发货|当新品卖)",
    ),
    (
        r"审批|审核|采购|补货|付款|退[款货](?!率)|预算|调价|报销|草稿|投放|供应商",
        r"(?:由|需要|要|得)?谁(?:来|负责)?(?:审批|审核|批准|签字|复核|批)"
        r"|(?:还要|需要|要不要|怎么)(?:审批|审核|报批)|能自己批",
    ),
    (
        r"利润|成本|费用|金额|售价|毛利|收入|销量|销售额|库存|补货|覆盖天数|可退数量|"
        r"转化率|退货率|退款率|广告|投产比|点击率|客单价|运费|关税|佣金|"
        r"(?a:\b(?:acos|roas|cpc|ctr|cvr|fba|moq)\b)",
        r"是?(?:怎么|如何)(?:计算|算|核算)(?:出来)?的?|(?:计算)?公式是什么|怎么算才对",
    ),
    (
        r"采购|退[款货](?!率)|收货|质检|审批|付款|补货|入库|出库|发货|订单|售后",
        r"怎么办|怎么处理|如何处理|下一步(?:呢|怎么办|怎么做|做什么)|需要哪些材料",
    ),
)


def resolve_followup(question: str, topic: str) -> str | None:
    """Combine a compatible previous knowledge topic with the unmodified question."""
    topic = topic.strip()
    if not topic or len(topic) > 120 or len(question) > 40:
        return None
    text = re.sub(r"\s+", "", question).rstrip("？?。！!")
    for subject, intent in _RULES:
        if re.fullmatch(rf"{_PREFIX}(?:{intent})[吗呢啊呀么]?", text) and re.search(subject, topic, re.I):
            return f"{topic} {question}"
    return None
