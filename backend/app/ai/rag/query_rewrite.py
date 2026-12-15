"""Local retrieval hints drawn from docs/knowledge_drafts, never policy answers."""

import re


def _code(pattern: str) -> str:
    # Chinese may touch a code, but MSKU and merchant IDs must not match SKU.
    return rf"(?<![a-z0-9_-])(?:{pattern})(?![a-z0-9_-])"


_DOMAINS = {
    "purchase": rf"采购|供应商|进货|供货商|货款|买货|{_code('po')}",
    "ads": rf"广告|投放|搜索词|{_code('acos|roas|tacos')}",
    "returns": r"退货|退款|退回的货|退回来|寄回|退件|售后|(?:买家|客户).{0,5}退",
    "stock": r"库存|存货|现货|补货|断货|缺货|仓里|仓库|在途|待检|次品|路上的货",
    "product": rf"{_code('sku|msku|asin|fnsku|listing')}|平台编码|卖家编码|内部货号|商品编码|亚马逊商品页",
}

_POLICY = re.compile(
    r"政策|制度|规定|法规|规则|上限|下限|额度|阈值|门槛|时限|期限|权限矩阵|承担|"
    r"最多|最低|最高|限额|多少[钱元万]|几级|多少级|几天内|多少天内|目标\s*(?:acos|roas)"
)

# Ordered within a domain: prefer a specific intent to a generic process lookup.
_INTENTS = {
    "purchase": (
        (r"自批|自己.{0,6}(?:批|审)|(?:同一人|一个人|兼任).{0,8}(?:批|审|付款)|(?:审批|付款).{0,8}(?:同一人|一个人|兼任)", "采购审批 职责分离"),
        (r"(?:换|其他|另一个|新的|变更).{0,6}(?:卡号|账户|账号|银行卡)|(?:卡号|账户|账号).{0,5}(?:换|改|变)", "付款异常 收款账户变更 停止支付 重新核实 升级"),
        (r"(?:报价|报批).{0,8}(?:查|看|核|审)", "采购审批流程 供应商报价版本 有效期 MOQ 交期"),
        (r"打钱|转账前", "付款前 核对清单 供应商 收款账户"),
        (r"打款|付钱|给钱|催款|付货款|付款前|批.{0,8}付款", "采购审批 付款前核对"),
        (r"(?<!最小)起订|起批|至少.{0,5}(?:订|买|拿)", "MOQ 最小起订量"),
        (r"少到|多到|[多少]收(?![^，。？]{0,10}(?:款|钱|费|元))|没到齐|分批到", "收货 实收数量 差异"),
        (r"谁.{0,4}[审批]|怎么批|谁签字|走什么流程", "采购审批 提交审批 审批人"),
    ),
    "ads": (
        (r"(?:烧钱|花费高|花得多).{0,10}(?:查|看|分析|排查)", "周期诊断步骤 对比 花费 归因销售额 广告订单 ACOS"),
        (r"(?:广告费|投放).{0,5}(?:调高|调低|涨|提高|减少)", "预算变更控制 提交草稿 当前值 建议值 否词"),
        (r"(?:几次|几下|很少).{0,3}点击.{0,10}(?:停|关)", "点击样本不足 指标波动 暂停 扩量 风险"),
        (r"没出单|不出单|没单|没.{0,3}转化|没人买|白烧|不成交", "广告花费 零转化 搜索词 归因延迟"),
        (r"(?:只|才)点了?\s*\d+\s*(?:次|下)|点击.{0,5}(?:太少|很少|不足|不够)|没几个人点", "点击次数 小样本保护"),
        (r"加钱|砍预算|调.{0,3}预算|预算.{0,5}(?:调(?!整)|改|加|减)|加大投放", "预算调整 草稿 人工审批"),
        (r"点一次|每次点击|单次点击", "CPC 广告花费 点击次数"),
        (r"投产比|回报率", "ROAS 广告归因销售额 广告花费"),
        (r"占.{0,5}全店|全店.{0,6}占比", "TACOS 广告花费 全店销售额"),
        (r"烧钱|花了多少|花出去", "广告花费 spend"),
    ),
    "returns": (
        (r"(?:坏了|损坏|破损|坏掉).{0,8}(?:上架|卖|售)", "退货收货 质量检查 质检分类 损坏品 良品 再次销售"),
        (r"(?:退东西|退货).{0,8}(?:开单|填单|问|登记)", "退货受理 建单 客户诉求 平台订单号 已发货数量"),
        (r"退钱.{0,6}财务|财务.{0,6}退钱", "退款结案 财务 核对 退款金额 原始凭证"),
        (r"再卖|能卖|上架|可售|重新卖|当新品|(?<!没)发出去", "退货入库 质检 可用库存"),
        (r"退钱|退了钱|钱.{0,5}退|到账|退给买家|收到.{0,5}退款", "退货授权 收货质检 退款核对"),
        (r"退多少\s*(?:件|个|箱)|退几件|多退|超退|没发货|没发出去", "原销售订单 已发货数量 可退数量"),
        (r"怎么处理|怎么办|怎么走|先做什么", "退货申请 退货授权 收货质检 退款"),
    ),
    "stock": (
        (r"撑.{0,5}(?:天|多久|周|月)|够卖|能卖几天|能卖多久|还能卖多少天|够用多久", "库存覆盖天数 可用库存 日均销量"),
        (r"在路上|路上的货|没到仓|还没到|在途.{0,8}(?:发货|算|卖)", "在途库存 可用库存"),
        (r"能卖|能发|可卖|能出库|可发货|能用多少|能分配", "可用库存 在手库存 锁定库存 次品库存 待检库存"),
        (r"补多少|补几件|要不要补|该不该补|快卖完|快断货", "补货建议 日均销量 在途库存 MOQ"),
    ),
    "product": (
        (r"对不上|对应|匹配|关联|一样|一回事|区别|区分|混用|当成|同一个|怎么对", "Listing 映射 内部 SKU"),
        (r"(?:卖家编码|卖家的商品编码).{0,4}(?:是什么|指什么|叫什么)", "MSKU 刊登映射"),
        (r"亚马逊商品页.{0,5}(?:编号|编码|标识)", "ASIN 商品页面标识"),
    ),
}


def expand_query(query: str) -> str:
    """Append missing retrieval concepts only for an unambiguous conversational intent."""
    text = query.lower()
    if not re.search(r"[一-鿿]", text):
        return query
    if re.search(r"(?<!是)不是|并非|不问|别查|不要查|不考虑|排除", text):
        return query

    domains = {name for name, pattern in _DOMAINS.items() if re.search(pattern, text)}
    # A daily cap can be a budget field, not a request for a policy threshold.
    if (domains == {'ads'} and re.search(r'日限额|日预算|每天的预算', text)
            and re.search(r'送审|提交|草稿|报批', text)
            and re.search(r'依据|填|写|说明|材料|提供', text)
            and not _POLICY.search(text.replace('日限额', '日预算'))):
        return query + ' 预算变更控制 提交草稿 当前值 建议值 调整原因 数据依据'
    if _POLICY.search(text):
        return query
    if (domains <= {'stock', 'purchase'} and re.search(r'采购|供货商|供应商|到货|实收|收货|卸货|超收', text)
            and re.search(r'超收|多出来|多送|多到|多发了|超过.{0,5}(?:订单|采购|订购)数量', text)
            and not re.search(r'款|发票|费用|金额', text)):
        return query + ' 收货异常处理 实收多于采购数量 隔离超收数量 入库'
    if not domains and re.search(r"订了?\s*\d+\s*(?:个|件|箱).{0,6}只(?:来|到|收)", text):
        return query + " 采购收货 异常处理 实收少于采购数量 差异 未到货 入库"
    if not domains and re.search(r"货号.{0,12}亚马逊.{0,5}(?:编码|编号)", text):
        return query + " 内部 SKU ASIN 商品 平台标识"
    if domains == {"stock", "purchase"} and re.search(r"补货.{0,10}(?:变成|转成|转为|生成)采购单", text):
        return query + " 补货建议 转采购单 审批 采购计划 供应商 收货仓"
    if domains == {"purchase"} and re.search(r"进货.{0,12}(?:建议|数量).{0,6}(?:靠不靠谱|准不准|合理)", text):
        return query + " 复核补货建议 销量窗口 建议数量 在途数量"
    if domains == {"purchase"} and re.search(r"最少.{0,6}订", text):
        return query + " MOQ 最小起订量 采购术语"
    # An SKU can qualify any operational query; returned stock has its own process.
    if len(domains) > 1:
        domains.discard("product")
    if "returns" in domains and not re.search(r"补货|缺货|断货|在途|够卖|撑多久", text):
        domains.discard("stock")
    if len(domains) != 1:
        return query

    for pattern, concepts in _INTENTS[domains.pop()]:
        if re.search(pattern, text):
            missing = [
                term
                for term in concepts.split()
                if not re.search(_code(term.lower()) if term.isascii() else term, text)
            ]
            return " ".join([query, *missing])
    return query
