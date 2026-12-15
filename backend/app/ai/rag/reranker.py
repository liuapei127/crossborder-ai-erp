"""Local second pass over already authorized retrieval hits."""

import re

_WINDOW = 32
_DEFINITION = re.compile(r'是什么意思|是什么|什么是|含义|定义|全称|指什么|名词解释')
_PROCEDURE = re.compile(
    r'如何|怎么|怎么办|能否|是否可以|可不可以|可以吗|需要|应该|必须|允许|禁止|谁|'
    r'流程|步骤|规则|条件|权限|职责|审批|处理|操作|调整|阈值|口径|公式|计算|sop'
)
_GLOSSARY = re.compile(r'术语|名词|词汇|缩写|字典|定义|glossary')
_RULE = re.compile(r'必须|不得|禁止|不可|不能|仅限|至少|应当|需要|须|先|核对|提交|审批|复核|登记|负责|[=<>≤≥]')
_NUMBERED = re.compile(r'(?m)^\s*#*\s*[(（]?[0-9一二三四五六七八九十]+[.、)）_ -]')


def _terms(text: str) -> set[str]:
    """Keep Latin identifiers whole and use overlapping Chinese bigrams."""
    terms = set()
    for word in re.findall(r'[a-z][a-z0-9]*|[一-鿿]{2,}', text):
        if word.isascii():
            terms.add(word)
        else:
            terms.update(word[i:i + 2] for i in range(len(word) - 1))
    return terms


def rerank(query: str, expanded: str, hits: list[dict]) -> list[dict]:
    """Return a stable permutation; leave generic queries and the tail alone."""
    query = query[:256].casefold()
    asks_for_steps = re.search(r'(?:流程|步骤|规则|条件|公式)\s*是什么', query)
    definition = bool(_DEFINITION.search(query)) and not asks_for_steps
    if len(hits) < 2 or not (definition or _PROCEDURE.search(query)):
        return hits.copy()

    topic = _DEFINITION.sub(' ', query)
    topic = re.sub(r'请问|如何|怎么办|怎么|能否|是否|可以|应该|需要|什么|哪些|处理|流程|规则|步骤|sop', ' ', topic)
    primary = _terms(topic)
    if not primary:
        return hits.copy()
    extra = _terms(expanded[:512].casefold()) - primary - _terms(query)

    def score(hit: dict) -> tuple[int, int]:
        source = (hit.get('source_file') or '')[:256].casefold()
        title = (hit.get('title') or source)[:256].casefold()
        heading = (hit.get('heading') or '')[:256].casefold()
        snippet = (hit.get('snippet') or hit.get('content') or '')[:1024].casefold()
        context = f'{title}\n{heading}\n{snippet}'
        labels = _terms(title + '\n' + heading)
        evidence = _terms(snippet)
        matched = primary & (labels | evidence)
        expansion = min(3, len(extra & (labels | evidence)))
        if not matched and not expansion:
            return 0, 0

        # Expanded vocabulary may break ties but cannot outweigh a direct match.
        relevance = 8 * len(matched) + 2 * len(primary & labels) + len(primary & evidence)
        glossary = bool(_GLOSSARY.search(title + '\n' + heading))
        if '待确认' in context or '待定' in context:
            return -1, 0
        if not matched:
            return 0, expansion
        if definition:
            quality = 4 * glossary + 2 * bool(re.search(r'是指|指的是|定义为', snippet))
        else:
            actionable = bool(_RULE.search(heading + '\n' + snippet))
            numbered = bool(_NUMBERED.search(context) or _NUMBERED.search(source))
            quality = 4 * actionable + 2 * (actionable and numbered) - 4 * glossary
        return relevance + quality, expansion

    return sorted(hits[:_WINDOW], key=score, reverse=True) + hits[_WINDOW:]
