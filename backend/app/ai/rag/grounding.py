"""Render permission-filtered retrieval hits; the model may only rank evidence."""

import json
import re

_MAX_HITS = 4
_PENDING = re.compile(r"草稿|草案|初稿|待确认|待定|未生效|征求意见|draft", re.I)
_BRACKETS = str.maketrans("[]", "［］")


def _citation(hit: dict) -> str:
    source = hit["source_file"]
    heading = hit["heading"]
    text = hit["snippet"]
    status = "原文摘录"
    # An action draft required by the approval rule is not a draft of the rule.
    status_text = re.sub(r"(?:生成|创建)(?:待审批)?草稿", " ", text)
    status_text = re.sub(r'\bdraft\s+待授权', '', status_text, flags=re.I)
    if hit.get("document_status"):
        status = hit["document_status"]
    elif any(_PENDING.search(field) for field in (source, heading, status_text)):
        status = "可能为草稿或待确认内容，请核实后再采用"

    # _snippet() embeds neighbor labels in the same string as document text.
    # Neither these labels nor arbitrary inline IDs are independent citations.
    excerpt = f"{source} · {heading}\n{text}".translate(_BRACKETS)
    return f"[{hit['chunk_id']}] {status}｜{excerpt}"


def _render(primary: list[dict], supplemental: list[dict]) -> str:
    sections = ["演示数据｜知识库依据"]
    sections.extend(map(_citation, primary))
    if supplemental:
        sections.append("补充依据（请一并核对适用条件和限制）")
        sections.extend(map(_citation, supplemental))
    return "\n\n".join(sections)


def lead_excerpt(query: str, hits: list[dict]) -> str:
    """Quote a complete source line, never a neighbor or a generated claim."""
    terms = set(re.findall(r'[a-z]+', query.lower()))
    for word in re.findall(r'[一-鿿]+', query):
        terms.update(word[i:i + 2] for i in range(len(word) - 1))
    if re.search('破损|损坏|次品', query):
        terms.update(('次品', '损坏', '可售', '可用库存'))
    if re.search('怎么[计]?算|公式', query):
        terms.add('=')
    best = 0
    lead = ''
    for hit in hits[:_MAX_HITS]:
        text = hit['snippet'].split('\n[')[0]
        if '```' in text or '~~~' in text:
            continue
        for line in text.splitlines():
            line = line.strip()
            if not 6 <= len(line) <= 180 or line.startswith(('#', '|', '>')):
                continue
            if not line.endswith(('。', '！', '？', '.')) and not (line.endswith('`') and '=' in line):
                continue
            score = sum(t in line.lower() for t in terms)
            if not score:
                continue
            if re.search('禁止|不得|未经|未放行|须经', line):
                score += 2
            if score > best:
                best = score
                label = '待核实原文' if '可能为草稿' in _citation(hit) else '相关原文'
                lead = f"{label} [{hit['chunk_id']}]：{line.translate(_BRACKETS)}\n\n"
    return lead


def extract_answer(hits: list[dict]) -> str:
    return _render(hits[:_MAX_HITS], []) if hits else ""


def select_answer(raw: str, hits: list[dict]) -> str | None:
    """Reject the entire selection on any invalid ID or non-array output."""
    if not isinstance(raw, str):
        return None
    try:
        ids = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(ids, list) or not ids:
        return None

    candidates = hits[:_MAX_HITS]
    remaining = {hit["chunk_id"]: hit for hit in candidates}
    if len(remaining) != len(candidates):
        return None  # Ambiguous IDs would silently hide one excerpt.
    selected = []
    for cid in ids:
        if not isinstance(cid, str) or not cid.strip() or cid not in remaining:
            return None
        selected.append(remaining.pop(cid))
    return _render(selected, list(remaining.values()))
