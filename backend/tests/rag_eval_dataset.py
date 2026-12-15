"""Small, versioned RAG evaluation set.

Expected values are chunk headings (or a heading substring), not answer text.
This keeps the set useful when the wording of the manuals changes slightly.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class RagCase:
    question: str
    expected_headings: tuple[str, ...] = ()
    kind: str = "business"
    should_find: bool = True


# These cases are backed by docs/业务名词.md and docs/业务流程.md and run offline.
CASES = (
    RagCase("SKU 和 ASIN 有什么区别？", kind="glossary"),
    RagCase("ACOS 是什么？", kind="glossary"),
    RagCase("ROAS 怎么计算？", kind="glossary"),
    RagCase("补货建议如何转成采购单？", ("补货建议", "采购单")),
    RagCase("采购入库前为什么要质检？", ("质检", "收货")),
    RagCase("退货商品质检后如何进入库存？", ("销售退货", "质检")),
    RagCase("FBA 发货后什么时候算在途？", ("FBA", "头程")),
    RagCase("广告太烧钱了，先查哪些数据？", ("广告", "ACOS"), "colloquial"),
    RagCase("仓库里还没验完的货算能卖的吗？", ("待检", "可用库存"), "colloquial"),
    RagCase("买家寄回来的东西坏了，还能上架卖吗？", ("退货", "质检"), "colloquial"),
    RagCase("系统让我进货，我怎么判断建议数量靠不靠谱？", ("补货", "库存"), "colloquial"),
    RagCase("供应商少送了货，剩下的能先记入库吗？", ("少发", "入库"), "colloquial"),
    RagCase("公司年假有几天？", should_find=False, kind="out_of_scope"),
    RagCase("出差住宿报销上限是多少？", should_find=False, kind="out_of_scope"),
    RagCase("员工停车补贴每月多少钱？", should_find=False, kind="out_of_scope"),
    RagCase("员工交通补贴标准是什么？", should_find=False, kind="out_of_scope"),
    RagCase("采购部每月津贴多少？", should_find=False, kind="out_of_scope"),
    RagCase("北京明天天气怎么样？", should_find=False, kind="out_of_scope"),
)

GLOSSARY_TERMS = ("FNSKU", "ACOS", "ROAS", "FBA", "RMA", "ASIN")

TERMS = '业务术语与指标口径'
STOCK = '库存与补货SOP'
ADS = '广告指标与预算调整规则'
BUY = '采购审批与付款职责分离'
RMA = '退货与售后处理流程'
MANAGED_PAIRS = (
    (TERMS, '商品与平台标识', 'SKU和ASIN有什么区别？', '咱们自己编的货号跟亚马逊商品编号有啥不同？'),
    (TERMS, '库存术语', '待检库存和锁定库存有什么区别？', '仓库里还没验完的货算能卖的吗？'),
    (TERMS, '采购与审批术语', '采购里的MOQ是什么意思？', '供应商最少让订多少件，这个叫啥？'),
    (STOCK, '复核补货建议', '复核补货建议要看哪些数据？', '系统让我进货，我怎么判断它建议的数量靠不靠谱？'),
    (STOCK, '转采购单与审批', '补货建议转采购单需要核对哪些信息？', '系统建议我补货，怎么把它变成采购单？'),
    (STOCK, '异常处理', '实收数量少于采购数量怎么办？', '订了100件只来了80件，剩下的能先记上吗？'),
    (ADS, '每日/周期诊断步骤', '广告周期诊断要对比哪些指标？', '广告烧钱了，先查哪些数据？'),
    (ADS, '预算与关键词变更控制', '提交广告预算变更草稿要填什么？', '想把广告费调高点，提交前得写清楚啥？'),
    (ADS, '常见风险', '广告归因销售额未回补会影响ACOS吗？', '广告刚跑了几次点击，能马上停掉吗？'),
    (BUY, '采购审批流程', '采购审批流程中采购人员要核对哪些报价信息？', '买货报批前，供应商的报价要查什么？'),
    (BUY, '付款前核对清单', '采购付款前核对清单有哪些？', '给供货商打钱之前要对哪些东西？'),
    (BUY, '异常与升级', '付款时供应商收款账户变更如何处理？', '对方突然让我把货款打到另一个卡号，还能付吗？'),
    (RMA, '受理与建单', '退货受理建单需要核对哪些信息？', '买家说要退东西，开单前我要问他什么？'),
    (RMA, '收货与质量检查', '退货收货质检后如何分类？', '买家寄回来的东西坏了，还能上架卖吗？'),
    (RMA, '退款与结案', '退款结案时财务需要核对哪些凭证？', '给买家退钱前财务得对一下啥？'),
)
