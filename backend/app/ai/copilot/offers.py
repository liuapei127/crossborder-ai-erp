"""One-turn read-only proposals. Only server-rendered choices can be confirmed."""
from __future__ import annotations

import re
from typing import Literal

from app.ai import chat_history, memory
from app.ai.schemas import GraphStepTrace
from app.core.config import settings

from .metrics import requested_stores

Kind = Literal["stock", "sales", "todos"]
QUESTIONS = {
    "stock": "按仓库和 SKU 汇总可用库存",
    "sales": "近7天按店铺和 SKU 汇总销量，降序取前5名",
    "todos": "我有哪些待办？",
}
SITES = {"美国站": "store-amz-us", "英国站": "store-amz-uk"}
TOPICS = {"库存": "stock", "可用库存": "stock", "销量": "sales", "热销商品": "sales", "待办": "todos"}
YES = re.compile(
    r"(?:可以[啊呀的]?|好[的啊呀哇]?|嗯嗯?|行啊?|没问题|确认|同意|OK|"
    r"(?:那)?(?:你)?(?:帮我)?(?:查查?|看看|查一下|看一下))", re.I
)
NO = re.compile(r"(?:算了|不用了?|取消|不必了?|不需要了?|不要了?|先?不查了?|不用查了?)")
ALL = re.compile(r"(?:全部都?|全都?|都|一[起块]|两个都|两项都)(?:帮我)?(?:查查?|看看?|查询|要)(?:一下|下)?")
INDEX = re.compile(r"(?:选|先查|先看)?第?([一二三四五六七八九两1-9])(?:个|条|项|种)?")
TOPIC = re.compile(r"(?:那就|那|就)?先?(?:帮我)?(?:查一下|看一下|看看|查查|查询|查|看|选)?(可用库存|库存|销量|热销商品|待办)")
SITE = re.compile(r"(?:那|换成?|改成|再看)?([英美])国?站(?:的|呢)?")
CAPABILITY = re.compile(
    r"你(?:都)?(?:能|可以|会)(?:帮我)?(?:查|查询|查看)(什么|哪些数据|哪些内容|哪些信息|"
    r"(?:[英美]国?站的?)?(?:库存|销量|待办)(?:[和与、或](?:库存|销量|待办))*)(?:吗|呢)?[？?。！!]*"
)
PROPOSAL = re.compile(
    r"(?:我(?:还|也)?(?:可以|能)|(?<!不)可以帮你|要不要|需要我|想不想|想先|要我|不如|是否需要).{0,22}?(?:查|看|列出|找)"
)
MENTION = re.compile(r"库存|可售数量|销量|热销|卖得.{0,4}好|卖得最多|待办")
GENERIC = re.compile(
    r"(?:一下|一看|一查|看|查|下|询)?(?:点儿?|些|一些|点什么|哪些|什么)?(?:你的|相关的?)?"
    r"(?:业务数据|经营数据|ERP数据|业务报表|店铺数据)(?:吗|呢|吧|呀|啊)?[，, ]*", re.I
)
HOLD = re.compile(r"(?:先|暂时|暂|现在|目前|这次|这轮)?(?:别|不要|不用|不必|不需要|无需|不着急|不急着|不)"
                  r"(?:直接|马上|实际|真的?|立即|现在|执行|帮我)?(?:查|读取|取数|打开)|先让我(?:选|决定|确认)")
OPTIONS = re.compile(r"查询选项|可查(?:询)?的?(?:内容|项目|数据)|可以查(?:询)?的?(?:数据|项目)|"
                     r"(?:给|列|提供|推荐|展示|显示|看看|提示).{0,18}(?:选项|供我选|让我选|可选项)|"
                     r"之间选|二选一|让我选|先给选择")
UNSUPPORTED = re.compile(
    r"SKU[-_ ]?\w|[A-Z]\d{3}|仓库|美西仓|国内仓|英国仓|美国仓|深圳仓|海外仓|FBA|"
    r"[日德法加澳]国?站|[一二三四五六七八九十\d]天|本周|上周|上月|本月|昨天|昨日|近\d|低于|超过|不足|"
    r"订单|退款|广告|利润|采购|成本|付款|审批|下单|修改|删除|预算|调价|发货|过账|"
    r"不要(?:查|看)?(?:库存|销量|待办)|排除|除了|不含", re.I
)


def enabled(user, params):
    return (settings.local_demo and settings.copilot_demo_router and user.explicit_identity
            and chat_history.clean_session_id(params.get("session_id")) and not params.get("query_mode")
            and not any(params.get(k) for k in ("sku_code", "warehouse_id", "sales_window_days")))


def allowed(user, kind):
    if kind == "todos":
        return True
    if user.role != "admin" and not user.allowed_store_ids:
        return False
    if kind == "stock":
        return user.can_access_module("inventory") and (user.role == "admin" or bool(user.allowed_warehouse_ids))
    return kind == "sales" and user.can_access_module("sales") and user.can_view_money


def question(kind, site):
    return (site + " " if site else "") + QUESTIONS[kind]


def capability(q):
    match = CAPABILITY.fullmatch(re.sub(r"\s+", "", q))
    if match:
        return [TOPICS[name] for name in re.findall("库存|销量|待办", match[1])] or list(QUESTIONS)
    return []


def menu_request(q):
    """Return None for ordinary questions, [] to pause, or ordered, fixed menu keys."""
    text = re.sub(r"\s+", "", q)
    if len(text) > 500:
        return None
    hold = HOLD.search(text)
    menu = OPTIONS.search(text)
    if not menu and not (hold and re.search(r"推荐|选项|选择|只想了解|可以看哪些", text)):
        if hold and not re.search(r"但|改查|只查|只看|换成|而是|先查|再查|为什么|是否|怎么", text):
            return []
        return None
    if UNSUPPORTED.search(text):
        return [] if hold else None
    names = re.findall("库存|销量|待办", text)
    if names:
        return list(dict.fromkeys(TOPICS[name] for name in names))
    if re.search(r"业务数据|经营数据|查询选项|可查|可以查|能查|查什么|先给(?:我)?选项", text):
        return list(QUESTIONS)
    return [] if hold else None


def proposal(text, requested):
    """Normalize a legacy verbal offer before display, never parse old chat as instructions."""
    kinds = list(dict.fromkeys(requested))
    for match in re.finditer(r"[^。！？!?\n]+", text):
        sentence = match[0]
        offer = PROPOSAL.search(sentence)
        if not offer or re.search(r"不能|无法|不可|不支持|没法", sentence[offer.start():]):
            continue
        mentions = MENTION.findall(sentence[offer.start():])
        generic = GENERIC.fullmatch(sentence[offer.end():].strip())
        if mentions or generic:
            if not kinds:
                kinds = list(QUESTIONS) if generic else list(dict.fromkeys(
                    "stock" if m in ("库存", "可售数量") else "todos" if m == "待办" else "sales"
                    for m in mentions
                ))
            intro = text[:match.start() + offer.start()].rstrip()
            intro = re.sub(r"(?:不过|但是|但|可以的话|如果你愿意|如果你需要|顺便(?:想想)?(?:今天)?)[，,]?$", "", intro)
            return intro.rstrip("，,"), kinds
    return text, kinds


def present(reply, kinds, site="", *, clarify=False):
    labels = [question(key, site) for key in kinds]
    if clarify and len(labels) > 1:
        prompt = "请选择一项，或回复“都查一下”。"
    elif len(labels) == 1:
        prompt = "要查询下面这项吗？回复“可以”即可查询。"
    else:
        prompt = "想先查哪一项？可以回复序号，也可以说“都查一下”。"
    intro = chat_history.plain_reply(reply.summary).rstrip()
    reply.summary = "【演示数据】" + (intro + "\n" if intro else "") + prompt
    reply.follow_up_questions = labels
    reply.graph_trace.append(GraphStepTrace(node="offer", summary="提供只读选项，等待选择"))
    return reply


def attach(reply, user, params, requested):
    text, kinds = proposal(chat_history.plain_reply(reply.summary), requested)
    if not kinds or not enabled(user, params):
        return reply
    stores = requested_stores(params.get("question") or "", params.get("store_id"))
    site = next((s for s, sid in SITES.items() if sid in stores), "")
    if stores and (not site or len(stores) != 1 or not user.can_access_store(SITES[site])):
        reply.summary = "【演示数据】请明确一个有权查询的站点。"
        return reply
    kinds = [key for key in kinds if allowed(user, key)]
    reply.summary = "【演示数据】" + text
    if not kinds:
        reply.summary += "当前没有可提供的授权查询选项。"
        return reply
    return present(reply, kinds, site)


def take(db, user, params):
    """The token alone cannot authorize a read. Check latest turn and exact grant fingerprint."""
    sid = chat_history.clean_session_id(params.get("session_id"))
    if not enabled(user, params):
        return None
    trace = memory.take_offer(user.user_id, user.role, sid)
    if not trace:
        return None
    turns = chat_history.recent_context(db, user, sid)
    if not turns:
        return None
    last = turns[0]["result"]
    if (last.trace_id != trace or last.route != "conversation" or not last.success
            or not any(step.node == "offer" for step in last.graph_trace)):
        return None
    for site in ("", *SITES):
        catalog = {question(key, site): key for key in QUESTIONS}
        if last.follow_up_questions and all(label in catalog for label in last.follow_up_questions):
            return [catalog[label] for label in last.follow_up_questions], site
    return None


def clean(q):
    return re.sub(r"[\s，,。!！~～]+", "", q).removesuffix("吧")


def select(q, kinds, site):
    """None means a new topic. Empty choices mean ask for a more specific selection."""
    for key in kinds:
        if q == question(key, site):
            return [key], site
    text = clean(q)
    if NO.fullmatch(text):
        return "cancel", site
    if switch := SITE.match(text):
        site = switch[1] + "国站"
        text = text[switch.end():].rstrip("？?")
        if not text:
            return kinds if len(kinds) == 1 else [], site
    if YES.fullmatch(text):
        return kinds if len(kinds) == 1 else [], site
    if ALL.fullmatch(text) or text in {"全部", "两个都", "两项都"}:
        return kinds, site
    if index := INDEX.fullmatch(text):
        number = index[1].replace("两", "二")
        i = int(number) if number.isdigit() else "零一二三四五六七八九".index(number)
        return kinds[i-1:i], site
    if topic := TOPIC.fullmatch(text):
        key = TOPICS[topic[1]]
        if key in kinds:
            return [key], site
    return None
