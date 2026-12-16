"""Closed vocabulary for outbound excerpts. No identifiers or free model prose."""
import re
import unicodedata
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Topic = Literal["runtime", "charging", "package", "size", "scratch", "zipper", "description",
                "remorse", "safety", "delivery", "other"]
# 中文释义、复核动作、保守的离线匹配。英文/德文/日文变体由模型补足。
THEMES = {
    "runtime": ("电池续航短", "按标称负载记录满电至关机时长，核对电芯批号和测试条件", r"battery (?:dies|drains|runs out) (?:too )?(?:fast|quickly)|short battery life|akku hält (?:nicht lange|nur kurz)|電池の持ちが悪い|续航(?:太|很)?短|耗电快|掉电快|续航很差"),
    "charging": ("无法充电", "分别复测线材、接口与适配器，记录充电指示和输入参数", r"(?:won't|will not|doesn't|can't|cannot|not) charg|lädt nicht|充電できない|无法充电|充不进"),
    "package": ("包装破损", "调取装箱与签收照片，复核外箱强度、护角和缓冲材料", r"(?:box|packag\w*|carton).{0,14}(?:crush|damag|torn|broken)|(?:damaged|crushed) (?:box|package)|verpackung.{0,10}beschädigt|箱が潰|(?:包装|外箱).{0,5}(?:破|压|薄)"),
    "size": ("尺寸不符", "实测长宽高和公差，逐站核对尺寸图与单位换算", r"尺寸|放不进|高度和描述|too (?:large|small|wide)|doesn't fit|zu groß"),
    "scratch": ("表面划伤", "对照出厂留样与开箱照片，检查接触面防护", r"刮痕|划痕|划伤|scratch|kratzer|傷が"),
    "zipper": ("拉链卡顿", "抽检拉链往复开合，拍摄卡点并核对齿距", r"拉链|zipper|reißverschluss"),
    "description": ("描述不符", "保存下单时的详情页，对照实物核实差异", r"与描述不符|not as described"),
    "remorse": ("买家偏好或误购", "核对选项与变体文案，单列主观偏好", r"买错|不喜欢|changed my mind"),
    "safety": ("异常发热或冒烟", "立即交质量负责人复核安全风险，保全照片及批号，按安全流程处理", r"冒烟|起火|过热|发烫|overheat|smok(?:e|ing)|火花|発煙|überhitzt"),
    "delivery": ("物流或退回进度", "核对退回运单、仓库签收时间及待检状态", r"寄回|待清点|未收到|never arrived"),
    "other": ("问题待核", "请客服补充问题现象、原单与商品标签照片", ""),
}

# Positive selection also masks unknown names, street names, numbers and prompt text.
WORDS = set("""a an the on in after before by for from to and or with without it its i my is was were runtime duration rapidly depletes losing loses low run runs keep keeps running needs powerbank half empty minutes poor terrible disappointing
not no only too all this that has have can could can't cannot won't will doesn't don't does every
at even of but just out up very really anymore barely fine ok good great problem problems issue
wrong work works working still well lasts last long short little life charge charging charged
charges recharge full fully battery power drains drain quickly fast dies died dead empty goes goes
flat minute minutes hour hours day morning lunch noon lunchtime evening afternoon overnight use
using needs plug plugged charger cable light turns off switch switches down shuts hold holds keep
won't won't-charge gets hot overheating overheats smoke smoking melted box carton package packaging
arrived crushed damaged broken torn was intact dented scratch scratched scratches screen small
large wide size wrong fit fits zipper stuck as described changed mind nothing device product
der die das ein eine den dem im am nach vor bis zum zur und oder aber mit ohne nicht kein keine
nur schon ist war wird geht funktioniert funktionierts hält lange kurz kaum akku akkulaufzeit
batterie schnell leer stunden stunde minuten voll geladen laden aufladen lädt lässt sich
wenigen wenigen mittag abend wieder früh verpackung beschädigt karton zerdrückt kaputt in ordnung
zu groß reißverschluss kratzer überhitzt einwandfrei problemlos reicht mal einen ganzen tag
kaum morgens mittags abends bereits keine probleme beim ladegerät trotz steckdose strom""".split())
PHRASES = """电池 续航 没问题 不是 没有 问题 正常 但是 只是 并非 很好 太短 很短 很差 不耐用 用不了多久 掉电快 续航时间 短 耗电快 无法充电 充电 充不进
是 包装 外箱 破损 压扁了 角 太薄 完好 未破损 刮痕 划痕 划伤 金属隔板 有明显 架子 宽度 比 页面 标注
大了 放不进 我的 书桌 夹缝 尺寸 图 与 实物 不符 和 高度 描述 对不上 不合适 商品 偏宽 详情页 不够清晰
颜色 买错了 自己 包裹 待清点 待复检 拉链 卡住 不够顺畅 能 换货 吗 如何 退回 已寄回 未找到订单 未收到
冒烟 起火 过热 不喜欢 无法 使用 电量 很快 没电 坏了 一天 不到 充满 就 关机 发烫
バッテリー 電池 の もち 持ち が 悪い すぐ 切れる 充電 できない できません しか もたない 持たない すぐに 減り 早い 早く 充電しても できず
時間 分 で なくなる ありません 問題ない 問題 ない は に も 満充電 なのに 昼 まで 朝 には 空 です
ません 短い 箱 潰れていた 潰れ 破損 包装 傷 ついていた 発煙 正常 大丈夫 良い だけ れた ました""".split()
_TOKENS = re.compile(r"[a-zA-ZÀ-ÿß]+(?:'[a-z]+)?|"
                     + "|".join(sorted(set(PHRASES), key=lambda s: (-len(s), s))) + r"|.", re.S)
MASK = "…"


def excerpt(raw: str) -> str:
    text = unicodedata.normalize("NFKC", raw[:3000]).replace("’", "'")
    text = re.sub(r"\S+@\S+|(?:https?://|www\.)\S+|[\w.-]*\d[\w.-]*", MASK, text, flags=re.I | re.ASCII)
    parts = []
    for match in _TOKENS.finditer(text):
        token = match[0]
        parts.append(token if token.lower() in WORDS or token in PHRASES or token in " .,!?。、「」" else MASK)
    return re.sub(r"[…\s]*…[…\s]*", " … ", "".join(parts)).strip()[:220] or MASK


NEGATIVE = {
    "runtime": r"续航(?:没问题|正常|很好)|(?:battery (?:life )?|runtime )(?:is )?(?:fine|good|great|ok)|no (?:issue|problem)s? with (?:the )?battery|(?:電池|バッテリー).{0,6}問題ない|akku hält lange",
    "charging": r"充电正常|charges? (?:just )?(?:fine|well)|lädt problemlos|充電.{0,3}問題ない",
    "package": r"(?:包装|外箱)(?:完好|未破损)|(?:package|box) (?:is |was )?(?:not damaged|intact)",
    "safety": r"(?:没有|并非|不是)(?:冒烟|起火|过热)|(?:no|not|doesn't) (?:smoke|overheat)",
    "size": r"尺寸(?:没问题|正常)",
}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Label(Strict):
    evidence_id: str
    topics: list[Topic] = Field(min_length=1, max_length=5)
    confidence: Literal["high", "low"]


class Classification(Strict):
    labels: list[Label]


def classify(text, prediction=None):
    denied = {k for k, pattern in NEGATIVE.items() if re.search(pattern, text, re.I)}
    matched = {k for k, (_, _, pattern) in THEMES.items() if pattern and re.search(pattern, text, re.I)} - denied
    selected = set(prediction.topics) if prediction else matched
    conflict = bool(selected & denied or "safety" in matched - selected)
    selected = (selected - denied - {"other"}) | (matched & {"safety"})
    low = not prediction or prediction.confidence == "low" or not selected or conflict
    return [k for k in THEMES if k in selected] or ["other"], low, conflict
