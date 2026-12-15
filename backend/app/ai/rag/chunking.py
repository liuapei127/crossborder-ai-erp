"""Shared Markdown structure, with separate builtin and upload windows."""

from collections.abc import Iterator
import re

from fastapi import HTTPException

from app.core.config import settings


def sections(title: str, text: str) -> Iterator[tuple[str, str, list[str]]]:
    path: list[tuple[int, str]] = []
    heading, parent = title, ""
    lines: list[str] = []
    fence = ""
    for line in text.splitlines():
        if fence:
            if re.fullmatch(r" {0,3}" + fence + fence[0] + r"*[ \t]*", line):
                fence = ""
        elif marker := re.match(r" {0,3}(`{3,}|~{3,})", line):
            fence = marker[1]
        elif match := re.match(r" {0,3}(#{1,6})[ \t]+(\S.*)", line):
            if lines:
                yield heading, parent, lines
                lines = []
            depth = len(match[1])
            while path and path[-1][0] >= depth:
                path.pop()
            parent = " > ".join(name for _, name in path)
            heading = re.sub(r"\s+#+$", "", match[2].strip())
            path.append((depth, heading[:72]))
        lines.append(line)
    if lines:
        yield heading, parent, lines


def split_sections(title: str, text: str) -> list[dict]:
    size = max(64, min(settings.rag_chunk_size, 420))
    overlap = max(0, min(settings.rag_chunk_overlap, size // 3))
    chunks = []
    for heading, parent, lines in sections(title, text):
        section = "\n".join(lines).strip()
        pos = 0
        while pos < len(section):
            end = min(len(section), pos + size)
            if end < len(section):
                br = max(section.rfind(ch, pos + size // 2, end) for ch in "\n。！？")
                if br >= 0:
                    end = br + 1
            content = section[pos:end].strip()
            if content:
                chunks.append(dict(heading=heading[:72], content=content, parent_context=parent))
                if len(chunks) > 200:
                    raise HTTPException(422, "单份文档最多 200 个切片，请调整正文或标题数量")
            if end == len(section):
                break
            pos = end - overlap
    if not chunks:
        raise HTTPException(422, "单份文档需有至少 1 个切片")
    return chunks
