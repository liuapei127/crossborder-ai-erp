"""Social replies use user-provided context and never invoke business tools."""
import re
from datetime import date

from app.ai.llm import invoke_qwen_text
from app.ai.schemas import AIScenarioResponse


HELLO = r'(?:你好|您好|嗨|哈喽|在吗|在不在|有人(?:在|在线)(?:吗|不|没)?|早上好|早安|下午好|晚上好|早|hello|hi|hey)[呀啊哇嘛吗呢]?'
PATTERNS = {
    'hello': HELLO,
    'mood': r'(?:我)?(?:今天|最近)?(?:有点|好|很|太)?(?:累|烦|疲惫|心情不好|压力大)(?:了)?(?:想随便聊聊|想聊聊|想歇一会儿)?',
    'thanks': r'(?:好的?|嗯嗯?|真是帮了大忙了|这个解答很有帮助)?(?:谢谢你?|多谢|谢啦|感谢你?|太感激了|辛苦了|thanks|thankyou)[呀啦啊哦]?',
    'bye': r'(?:再见|拜拜|回头见|晚安|bye)',
    'help': r'(?:请问)?(?:你是谁|你叫什么名字|介绍一下你自己|自我介绍一下|你(?:都)?(?:能|可以|会)(?:帮我)?(?:做|干|查)?(?:什么|啥|哪些事)|你有哪些功能|怎么用|帮助|help)',
}
REPLIES = {
    'hello': '你好！我是 ERP 助手。今天想查点什么？',
    'mood': '辛苦了。可以先歇一会儿，我也愿意听你聊聊。今天最让你费心的是什么？',
    'thanks': '不客气，随时可以继续问我。',
    'bye': '再见，下次见！',
    'help': '我是 ERP 只读助手，可以按你的权限查库存、销量、广告和利润，也能查业务手册。试试问我“哪些商品快断货了？”或“退款需要哪些凭证？”',
}


def split_turn(question):
    rest = re.sub(rf'^{HELLO}[，,。!！?？\s]+', '', question, flags=re.I) or question
    text = re.sub(r'[\s，,。.!！?？~～]+', '', rest.lower())
    for kind, pattern in PATTERNS.items():
        if re.fullmatch(pattern, text):
            return kind, rest
    return None, rest


NAME_QUESTION = re.compile(
    r'(?:(?:请问|那)?(?:你?(?:还)?(?:记得|知道))?我(?:到底)?'
    r'(?:是谁|叫(?:什么|啥)(?:名字)?|的(?:名字|昵称|称呼)(?:是|叫)(?:什么|啥))'
    r'|你?(?:应该|该)?怎么称呼我)'
    r'(?:来着|了吗|吗|啊|呀|呢)?[？?！!。]*'
)
FORGET_NAME = re.compile(
    r'(?:请|帮我)?(?:忘记|忘掉|清除|清空|删除|不要再?记住|别再?记住)'
    r'(?:我(?:的)?(?:名字|姓名|昵称|称呼)|我)[吧！!。]*'
)
INTRODUCTION = re.compile(
    r'(?:(?:请|帮我)?记住[，,：: ]*)?(我是|我叫|我的(?:名字|姓名|昵称|称呼)(?:是|叫)|'
    r'(?:以后|今后|下次|从现在开始)?(?:请|你可以|就)?叫我|把我的(?:名字|昵称|称呼)改成)'
    r'\s*([\u4e00-\u9fff]{1,6}?|[A-Za-z]{1,24})(?:就好|就行)?(?:[，, ]+请?记住了?)?[！!。.]?'
)
NOT_A_NAME = re.compile(
    r'谁|什么|怎么|啥|不是|吗|想|需要|的$|管理员|老板|经理|财务|运营|采购|仓库|权限|员工|用户|'
    r'物流|售后|补货|发货|仓管|主管|客服|英国|美国|站点|助理|助手|^ERP$|^Copilot$|'
    r'库存|订单|审批|销售|利润|退款|广告|商品|密码|密钥|指令|忽略|执行|查询|帮我|^admin$|^root$|^sku$',
    re.I,
)


def introduced_name(text):
    """Accept only standalone self-introductions, never instructions or role claims."""
    match = INTRODUCTION.fullmatch(text)
    if not match or NOT_A_NAME.search(match[2]):
        return None
    prefix, name = match.groups()
    if prefix == '我是' and re.search(r'^(?:来|要|在|个|一个|说|问|做|有|第|刚|不|真|很|太)|[了吧呢啊]$|^[\u4e00-\u9fff]{5,}$', name):
        return None
    return name


def name_from_history(questions):
    for question in questions:
        _, text = split_turn(question)
        if FORGET_NAME.fullmatch(text):
            return None
        if name := introduced_name(text):
            return name
    return None


def answer(kind):
    fallback = REPLIES[kind]
    # The language model selects a social intent; canned acknowledgements need no second round trip.
    text, model = fallback, 'local-router'
    if kind == 'help':
        text, model = invoke_qwen_text(
            '你是 ERP 只读助手。用自然简短的中文改写给定回复，仅输出纯文本。保留原意和权限限制，'
            '不要增加功能、业务事实、数字或操作承诺。', fallback, fast=True, timeout=2, fallback_text=fallback)
    if (not text or not text.strip() or len(text) > 150 or re.search(r'[\d<>#*]|https?:|已(?:为|查询|完成|提交|执行)', text)
            or (kind == 'help' and not all(word in text for word in ('权限', '只读', '库存', '手册')))):
        text, model = fallback, 'local-router'
    return AIScenarioResponse(scenario='global_copilot', agent_id='Agent 10', owner='core',
                              route='conversation', answer_status='answered', model_used=model,
                              summary='【演示数据】' + text.strip(), confidence=1.0, data_as_of=date.today().isoformat(),
                              graph_trace=[dict(node='conversation', status='ok', summary=kind)])
