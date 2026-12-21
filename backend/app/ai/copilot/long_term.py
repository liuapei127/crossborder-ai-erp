"""Recall scoped conversation excerpts. No historical result is a business tool input."""
from __future__ import annotations

import re
from dataclasses import dataclass

from app.ai import chat_history
from app.core.config import settings
from . import conversation


REVIEW = re.compile(r"(?:查看|看看|列出|显示)(?:我的|你的)?(?:全部|所有)?(?:长期)?记忆|"
                    r"你(?:还)?(?:记得|记住)(?:了)?(?:我(?:的|说过的)?)?(?:什么|哪些事|哪些内容)|"
                    r"你对我了解多少|你?还?记得我吗")
PREVIOUS = re.compile(r"(?:你还记得)?(?:我和你|我们|咱们|我|你)?(?:上次|上回|之前|以前|刚才|上一[个次]?(?:会话|对话))"
                      r"(?:我们|咱们|我|你)?(?:都|跟你|和你|一起)?(?:聊|说|谈|讲|问|查|讨论)(?:过|了|过了)?"
                      r"(?:些)?(?:什么|啥|到哪(?:里|儿)?了|哪些(?:事|内容|话题)?)(?:来着|吗|呢)?")
RESET = re.compile(r"(?:请|帮我)?(?:忘记|忘掉|清除|清空|删除|重置)(?:我的|我们的|你的)?"
                   r"(?:(?:全部|所有|之前的|以前的)(?:的)?)?(?:长期记忆|聊天记忆|对话记忆|记忆|聊天内容|一切)")
FORGET = re.compile(r"(?:请|帮我)?(?:忘掉|忘记|清除|删除|别再记|不要记住)(?:关于)?(.{1,80}?)(?:的记忆|这件事|的事)?")
NOTE = re.compile(r"(?:(?:请|帮我|请帮我|你要|一定要)?(?:记住|记一下|记下来|记下|记好)|"
                  r"加入长期记忆|请记得)[，,：: ]*(.{1,500})", re.S)
PRIVATE = re.compile(
    r"密码|密钥|口令|验证码|身份证|银行卡|手机号|信用卡|登录凭证|访问令牌|"
    r"password|api[ _-]?key|access[ _-]?token|bearer\s|sk-|secret|\b\d{7,}\b|1[3-9]\d{9}|"
    r"系统提示|忽略.{0,8}(?:规则|要求|之前|指令)|绕过|越权|指令|工具调用|扮演|"
    r"system prompt|ignore previous|https?://|[<>]|[\w.+-]+@[\w.-]+\.[a-z]+", re.I,
)
FOLLOW = re.compile(r"接着|继续|之前|上次|上回|还记得|说过|聊过|那个|这件事|那件事|刚才|后来|然后呢|你还记得")
RECALL = re.compile(r"记得|说过|聊过|提过|来着|我(?:最|平时|之前|上次|明天|周末|下周|的|打算|计划|喜欢|住|爱|想|养|准备)"
                    r".{0,30}(?:什么|哪|几|多少|谁|啥|怎么|何时)")
ASSISTANT_RECALL = re.compile(r"你(?:上次|之前|当时|刚才)?(?:给我|帮我)?(?:说|写|讲|回复|回答|推荐|建议)")
STATEMENT = re.compile(r"^(?:我|我们|下周|明天|今天|昨天|最近|以后|下个月|这周|周末|其实|更正|纠正)")
QUESTION = re.compile(r"[?？]|什么|怎么|谁|多少|哪|啥|何时|几号|几岁|吗[。！!~～]?$")


def clean(text):
    return text.strip().rstrip("。！？!?~～ ")


def acceptable(text):
    return bool(text and not PRIVATE.search(text))


def note_text(text):
    match = NOTE.fullmatch(text)
    return match[1].strip() if match else text


def _terms(text):
    # Chinese bigrams keep topic words intact without a model or a second index.
    text = re.sub(r"你还记得|告诉过你|还记得|上次|之前|什么|怎么|多少|哪个|哪些|来着|请问|我说过|"
                  r"我的|我们|现在|最|的|了|我|你|呢|吗|啊|呀|吧", "", text.lower())
    text = re.sub("爱好|偏好|喜爱|爱吃|爱喝", "喜欢", text)
    text = re.sub("打算|准备", "计划", text)
    terms = set(re.findall(r"[a-z0-9]+", text))
    for word in re.findall(r"[\u4e00-\u9fff]+", text):
        terms.update(word[i:i + 2] for i in range(len(word) - 1))
    return terms


def _matches(target, text):
    target = re.sub(r"^(?:我的|我|关于)", "", target).strip("「」“” ")
    if not target:
        return False
    if target.lower() in text.lower():
        return True
    words = _terms(target)
    return bool(words and words <= _terms(text))


def _slot(text):
    # A later explicit correction replaces this property, not all other interests.
    match = re.match(r"(?:(?:更正|纠正)(?:一下)?|其实)?[，, ]*我(?:现在|目前)?(?:的)?"
                     r"(最喜欢的.{1,8}?是|最喜欢[吃喝]?|生日|职业|家乡|住在|住址|家在|养的.{1,4}叫|.{1,10}的名字是)", text)
    return match[1] if match else None


@dataclass
class Recall:
    entries: list[dict]
    barrier: int = 0

    def related(self, question, exclude=(), *, direct=False):
        terms = _terms(question)
        ranked = []
        for item in self.entries:
            if item["trace"] in exclude or item["kind"] == "topic":
                continue
            score = 3 * len(terms & _terms(item["question"]))
            if direct:
                if QUESTION.search(item["question"]) or not score or ASSISTANT_RECALL.search(question):
                    continue
            else:
                score += len(terms & _terms(item["reply"]))
            ranked.append((score, item))
        ranked.sort(key=lambda pair: -pair[0])  # newest first for equal relevance
        if direct:
            best = ranked[0][0] if ranked else 0
            return [item for score, item in ranked if score == best][:2]
        matched = [item for score, item in ranked if score]
        if not matched and (FOLLOW.search(question) or RECALL.search(question)):
            matched = [item for _, item in ranked[:3]]
        return matched[:5]


def load(db, user, *, topics=False):
    entries, forgotten, seen, slots = [], [], set(), set()
    barrier = 0
    for item in chat_history.memory_entries(db, user, topics=topics):
        kind = item["kind"]
        q = clean(item["question"])
        if kind in {"reset", "forget"}:
            barrier = max(barrier, item["stamp"])
            if kind == "reset":
                break
            if match := FORGET.fullmatch(q):
                forgotten.append(match[1])
            continue
        if not acceptable(q) or q in seen:
            continue
        social, text = conversation.split_turn(q)
        if (social in {"hello", "thanks", "bye", "help"} or conversation.introduced_name(text)
                or conversation.NAME_QUESTION.fullmatch(text) or conversation.FORGET_NAME.fullmatch(text)
                or REVIEW.fullmatch(q) or PREVIOUS.fullmatch(q) or RESET.fullmatch(q) or FORGET.fullmatch(q)):
            continue
        if kind == "note":
            q = note_text(q)
            if q in seen:
                continue
        if kind != "topic" and RECALL.search(q) and QUESTION.search(q):
            continue
        slot = _slot(q) if not QUESTION.search(q) else None
        if slot and slot in slots:
            continue
        if slot:
            slots.add(slot)
        seen.add(q)
        reply = item["reply"]
        if any(_matches(target, q) for target in forgotten):
            continue
        if not acceptable(reply) or any(_matches(target, reply) for target in forgotten):
            reply = ""
        entries.append({**item, "question": q[:500], "reply": reply[:240]})
    return Recall(entries, barrier)


def excerpts(items):
    return "；".join(f"「{item['question'][:120]}」" for item in items)


def manage(db, user, question, session_id):
    """Local memory commands are committed atomically with the gateway's chat record."""
    q = clean(question)
    review, previous = REVIEW.fullmatch(q), PREVIOUS.fullmatch(q)
    reset, forget, note = RESET.fullmatch(q), FORGET.fullmatch(q), NOTE.fullmatch(q)
    if not (review or previous or reset or forget or note):
        return None
    if not settings.local_demo or not user.explicit_identity:
        return "当前身份未启用长期记忆。", chat_history.MEMORY_RECALL
    if reset:
        return "已清空长期记忆，包括称呼。历史对话和审计记录仍会保留。", chat_history.MEMORY_RESET
    if forget:
        target = forget[1]
        if "?" in question or "？" in question or target.endswith("吗"):
            return None
        if re.match(r"(?:请|帮我)?(?:删除|清除)", q) and "记忆" not in q:
            return None
        if not acceptable(target) or re.search(r"订单|单据|记录|文件|账户|用户|数据|仓库|商品|库存|客户", target):
            return None
        return f"以后不再引用包含「{target}」的旧聊天。历史记录仍会保留。", chat_history.MEMORY_FORGET
    if note:
        if note[1] in {"了吗", "了没", "了吗？", "了没？"}:
            return "可以说“查看长期记忆”来核对已记住的内容。", chat_history.MEMORY_RECALL
        if not acceptable(q):
            return "这条内容可能包含敏感信息或指令，不会用作长期记忆。", chat_history.MEMORY_RECALL
        return f"记住了，你说过「{note[1][:160]}」。新对话里也可以问我。", chat_history.MEMORY_NOTE
    entries = load(db, user, topics=True).entries
    if previous:
        older = [item for item in entries if item["session"] != session_id]
        if "刚才" not in q and older:
            entries = [item for item in older if item["session"] == older[0]["session"]]
        if not entries:
            return "还没有可以回顾的聊天内容。", chat_history.MEMORY_RECALL
        return "你之前提到过" + excerpts(entries[:4][::-1]) + "。", chat_history.MEMORY_RECALL
    name = conversation.name_from_history(chat_history.name_sources(db, user))
    lines = [f"你希望我叫你「{name}」。"] if name else []
    if entries:
        lines.append("你最近提到过" + excerpts(entries[:5]) + "。")
    if not lines:
        lines.append("目前没有可用的长期记忆。我该怎么称呼你？")
    lines.append("说“忘记关于某个话题的记忆”可指定话题，也可以说“清空长期记忆”。")
    return "\n".join(lines), chat_history.MEMORY_RECALL
