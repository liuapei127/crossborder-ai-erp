"""Recognize request wording without rewriting the question used for authorization."""
import re
import unicodedata

from .conversation import split_turn


_VERB = r"(?:查询|查看|检查|展示|显示|查一?查|看一?看|查|看|核对|了解|知道|确认)(?:一下子?|下)?"
_PREFIX = re.compile(
    rf"(?:请问|请你?|麻烦你?|帮我|帮忙|给我|替我|我让你|我想(?:要|让你)?|能不能|可以|能否|"
    rf"(?:先|再|顺便)(?=\s*(?:帮我|帮忙|给我|替我|{_VERB}))|{_VERB})[，,\s]*"
)
_INVENTORY = re.compile(
    r"(?:(?:现在|目前|当前|最新|实时)的?)?(?:可用|可售)?库存"
    r"(?:情况|明细|数量|还有多少件?|有多少件?|是多少|怎么样|如何|多少件?)?"
    r"(?:呢|吧|啊|呀|吗|可以吗)?[。？！?!]*"
)


def request_body(question: str) -> str:
    """Consume leading request words only. Keep scope, product modifiers and negatives."""
    _, text = split_turn(question.strip())
    pos = 0
    while match := _PREFIX.match(text, pos):
        pos = match.end()
    return text[pos:]


def bare_inventory(question: str) -> bool:
    """Only an unqualified inventory question can implicitly continue a selection."""
    return bool(_INVENTORY.fullmatch(re.sub(r"\s+", "", request_body(question))))


_PLACE = r"(?:[美英]国?[站仓区]|美西仓|深圳仓|国内中转仓|海外仓|FBA(?:仓)?)"
_TIME = r"(?:(?:最近|近|过去)\d+天|最近|现在|目前|当前|最新)"
_MEASURE = r"(?:(?:可用|可售|分仓|现有)?库存|销量|销售额|广告|贡献利润|利润|在途|平均库龄|库龄)"
_LEADING_SCOPE = re.compile(
    rf"^(?:(?:在|按)?(?:{_PLACE}|{_TIME})的?|换成?|我?那[个款]?|我?这[个款]|商品名(?:称)?[为:]?|商品:|产品:)+", re.I)
_SUBJECT_END = re.compile(
    rf"的?(?:在?{_PLACE}|{_TIME}|(?:一共|总共|合计|总)?{_MEASURE}|"
    r"还有没有|有没有|是否有|还剩|还有|还够|还能|剩几|剩多少|有多少|能卖|够卖|需要补|补多少|补货|退货|怎么样|赚|挣|呢)", re.I)
_REFERENCE = re.compile(r"(?:这|那|该|上面这|刚才那)(?:个|款)?(?:商品|产品|货品)?|它")


def product_subject(question: str) -> str:
    """Extract a candidate only. Never change the original request used for authorization."""
    text = unicodedata.normalize("NFKC", request_body(question))
    text = re.sub(r"\s+", "", text).strip("，,。?!: ")
    text = re.sub(r"[‐‑‒–—―−]", "-", text)
    text = request_body(_LEADING_SCOPE.sub("", text)).lstrip(",:")
    # A metric-first request must keep its object, e.g. 库存：旅行收纳袋.
    text = re.sub(rf"^{_MEASURE}(?::+|[里中]?有没有|[里中]?是否有|[里中]的?)", "", text)
    text = re.sub(r"^(?:有没有|是否有)(?=.+库存)", "", text)
    text = re.sub(r"^(?:商品|产品)(?=[“‘「『\"'《【\[])", "", text)
    text = _LEADING_SCOPE.sub("", text)
    subject = _SUBJECT_END.split(text, 1)[0].rstrip("的,，:。?!")
    subject = re.sub(r"[“”‘’「」『』\"'《》【】\[\]]", "", subject)
    subject = re.sub(r"[()]+", "-", subject).strip("-")
    subject = re.sub(r"(?<=色)款$", "", subject)
    subject = re.sub(r"(?:这款|这个)(?:产品|商品)?$", "", subject)
    return subject


_DIMENSION = r"(?:仓库|店铺|站点|商品|产品|日期|履约方式|币种|归因窗口|SKU(?!-))"
_GROUPING = re.compile(
    rf"(?:按|每|各)(?:个|款|家)?{_DIMENSION}(?:(?:以及|和|与|及|、|,|，){_DIMENSION})*", re.I
)
_STAT_METRIC = (
    r"(?:在库数量|可用库存|可售库存|预留数量|次品数量|待检数量|在途数量|已发货件数|"
    r"销售净收入|商品成本|平台费|退款金额|广告花费|广告订单数|广告点击|点击数|贡献利润|销量|销售额)"
)
_MEASURE_PREFIX = re.compile(rf"{_STAT_METRIC}(?:以及|和|与|及|、|,|，)(?={_STAT_METRIC})")


def aggregate_object(question: str) -> str:
    """Remove grouping instructions before resolving names on an aggregate query."""
    text = re.sub(r"\s+", "", request_body(question))
    text = _GROUPING.sub("", text)
    text = re.sub(r"^仅(?=海外仓|美西仓|深圳仓|英国仓|美国仓|FBA)", "", text, flags=re.I)
    text = _MEASURE_PREFIX.sub("", text)
    text = re.sub(r"统计|分组|汇总|分别|列出|总共|一共|合计", "", text)
    # Only strip a control word when a known measure follows. Never drop
    # free text after a separator: it can still identify a named product.
    text = re.sub(rf"(?:只列|只显示|仅保留|只保留|保留|筛选日?|按)(?={_STAT_METRIC})", "", text)
    text = re.sub(r"花费(?:超过|大于|低于|小于|不足|至少|[<>])\d+(?:\.\d+)?元?的?(?=广告)", "", text)
    return text


def single_reference(question: str) -> bool:
    text = re.sub(r"\s+", "", request_body(question))
    return bool(re.match(rf"^(?:{_REFERENCE.pattern})的?{_MEASURE}", text))
