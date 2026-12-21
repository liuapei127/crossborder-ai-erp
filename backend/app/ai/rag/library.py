"""Versioned document store for the single-host ERP. Only catalogued versions are readable."""
from __future__ import annotations

from collections import OrderedDict, defaultdict
from datetime import datetime, timezone
from functools import lru_cache
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
from threading import Lock
from uuid import uuid4
from zipfile import ZipFile

from fastapi import HTTPException
from filelock import FileLock
from sqlalchemy import select

from app.core.database import SessionLocal
from app.models.entities import AuditLog

from app.core.config import settings
from app.core.security import UserContext
from .deadline import remaining
from .hybrid_rag import DocChunk, _tokenize_mixed, hybrid_rag

MAX_FILE = 5 * 1024 * 1024
MAX_CHARS = 50_000


def root() -> Path:
    return settings.knowledge_dir / settings.rag_database


def catalog_lock() -> FileLock:
    # Writers and GC take publish.lock first. Readers never wait on embedding.
    return FileLock(str(root() / "catalog.lock"), timeout=remaining(10))


def _committed(marker: str) -> bool:
    # A fresh locking read waits for an in-flight InnoDB commit to settle.
    with SessionLocal() as db:
        return db.scalar(select(AuditLog.id).where(
            AuditLog.id == marker, AuditLog.resource_type == "knowledge_document",
        ).with_for_update()) is not None


def _replace(source: Path, target: Path) -> None:
    source.replace(target)
    if os.name == "posix":
        fd = os.open(target.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def publish_catalog(db, docs: dict, marker: str) -> None:
    pending = root() / f"catalog.{marker}.pending"
    with catalog_lock():
        atomic_write(pending, docs)
        try:
            db.commit()
        except Exception:
            db.rollback()
            # Lost acknowledgement is not proof of rollback. Keep pending if
            # the independent lookup is unavailable so recovery can retry.
            if not _committed(marker):
                pending.unlink()
                raise
        _replace(pending, root() / "catalog.json")


def catalog() -> dict:
    if not root().exists():
        return {}
    with catalog_lock():
        return catalog_under_lock()


def catalog_under_lock() -> dict:
    """Caller holds publish.lock (GC) or catalog.lock (reader)."""
    path = root() / "catalog.json"
    candidates = [p for p in root().iterdir() if p.match("catalog.*.pending")]
    if len(candidates) > 1:
        raise RuntimeError("Multiple unresolved knowledge publications")
    for pending in candidates:
        if _committed(pending.stem.split(".")[1]):
            try:
                _replace(pending, path)
            except FileNotFoundError:
                # GC and a reader may independently resolve the same marker.
                if pending.exists() or not path.exists():
                    raise
        else:
            pending.unlink(missing_ok=True)
    return json.loads(path.read_text("utf-8")) if path.exists() else {}


def atomic_write(path: Path, data) -> None:
    tmp = path.with_suffix(f".{uuid4().hex}.tmp")
    try:
        with tmp.open("w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        _replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def read_text(name: str, raw: bytes) -> str:
    if not raw or len(raw) > MAX_FILE:
        raise HTTPException(422, "请选择非空文件，大小不能超过 5 MB")
    suffix = Path(name).suffix.lower()
    if len(name) > 120 or re.search(r"[/\\:\x00-\x1f]", name) or suffix not in {".md", ".txt", ".pdf", ".docx"}:
        raise HTTPException(422, "仅支持文件名不超过 120 个字符的 MD、TXT、PDF 和 DOCX")
    try:
        if suffix == ".pdf":
            from pypdf import PdfReader

            pdf = PdfReader(BytesIO(raw))
            if pdf.is_encrypted or len(pdf.pages) > 100:
                raise HTTPException(422, "请使用未加密且不超过 100 页的文字版 PDF")
            text = "\n\n".join(page.extract_text() or "" for page in pdf.pages)
        elif suffix == ".docx":
            from docx import Document
            from docx.text.paragraph import Paragraph

            with ZipFile(BytesIO(raw)) as z:
                if len(z.infolist()) > 1000 or sum(f.file_size for f in z.infolist()) > 25 * 1024**2:
                    raise HTTPException(422, "DOCX 解压后过大，请拆分文档")
            parts = []
            for block in Document(BytesIO(raw)).iter_inner_content():
                if isinstance(block, Paragraph):
                    parts.append(block.text)
                else:
                    parts.extend(" | ".join(cell.text for cell in row.cells) for row in block.rows)
            text = "\n".join(parts)
        else:
            text = raw.decode("utf-8-sig")
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(422, "无法读取文档。请检查文件格式，MD 和 TXT 需使用 UTF-8 编码") from None
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(text) > MAX_CHARS:
        raise HTTPException(422, "提取的正文超过 5 万字，请先拆分")
    if "\x00" in text or not _tokenize_mixed(text):
        raise HTTPException(422, "未提取到可检索文字。扫描件请先转换为文字版")
    return text


def split_text(title: str, text: str) -> list[dict]:
    from .chunking import split_sections

    chunks = split_sections(title, text)
    if not chunks or len(chunks) > 200:
        raise HTTPException(422, "单份文档需有 1 至 200 个切片，请调整正文或标题数量")
    return chunks


def to_chunks(doc: dict, version: dict, pieces: list[dict]) -> list[DocChunk]:
    collection = "" if version.get("index") == "local" else version.get("vector_collection")
    return [DocChunk(
        f"{version['key']}#C{i:03d}", f"{doc['title']} · V{version['number']}",
        part["heading"], part["content"],
        _tokenize_mixed(f"{doc['title']} {part.get('parent_context', '')} {part['heading']} {part['content']}"),
        vector_collection=collection, parent_context=part.get("parent_context", ""),
    ) for i, part in enumerate(pieces, 1)]


def current(doc: dict) -> dict:
    return doc["versions"][doc["active"] - 1]


def read_version(version: dict) -> dict:
    return json.loads((root() / f"{version['key']}.json").read_text("utf-8"))


_chunk_cache: OrderedDict[tuple, list[DocChunk]] = OrderedDict()
_chunk_cache_lock = Lock()
_CHUNK_CACHE_SIZE = 64


def load_chunks(doc: dict, version: dict) -> list[DocChunk]:
    if settings.rag_online_demo:
        from .online_demo import snapshot
        item = snapshot()['managed'].get(version['key'])
        if not item:
            return []
        return to_chunks(doc, dict(version,index='milvus',vector_collection=item['collection']),item['pieces'])
    # Version files are immutable, but their directory, publication metadata and
    # file stamp belong in the key. Permission checks still read the catalog every time.
    path = root() / f"{version['key']}.json"
    stat = path.stat()
    key = (str(path), stat.st_mtime_ns, stat.st_size, version['key'], doc['title'],
           version.get('index'), version.get('vector_collection'))
    with _chunk_cache_lock:
        cached = _chunk_cache.get(key)
        if cached is not None:
            _chunk_cache.move_to_end(key)
            return list(cached)
    source = json.loads(path.read_text("utf-8"))
    chunks = to_chunks(doc, version, source["pieces"])
    with _chunk_cache_lock:
        _chunk_cache[key] = chunks
        _chunk_cache.move_to_end(key)
        while len(_chunk_cache) > _CHUNK_CACHE_SIZE:
            _chunk_cache.popitem(last=False)
    return list(chunks)


def visible(doc: dict, user: UserContext) -> bool:
    return user.role == "admin" or (not doc["archived"] and ("*" in doc["roles"] or user.role in doc["roles"]))


def chunk_count(version: dict) -> int:
    if settings.rag_online_demo:
        from .online_demo import snapshot
        return len(snapshot()['managed'].get(version['key'], {}).get('pieces', []))
    return version['chunks']


def summary(doc: dict, admin: bool) -> dict:
    version = current(doc)
    return {
        "id": doc["id"], "title": doc["title"], "builtin": False, "archived": doc["archived"],
        "roles": doc["roles"] if admin else ([] if "*" not in doc["roles"] else ["*"]),
        "active": doc["active"], "revision": doc["revision"], "filename": version["filename"],
        "chunks": chunk_count(version), "index": version["index"], "updated": doc["updated"],
    }


def manuals() -> dict[str, list[DocChunk]]:
    hybrid_rag.ensure_indexed()
    grouped = defaultdict(list)
    for c in hybrid_rag.chunks:
        grouped[c.source_file].append(c)
    return {f"manual-{Path(name).stem}": chunks for name, chunks in grouped.items()}


def total_chunks() -> int:
    """Return total searchable chunk count across built-in manuals and active managed documents."""
    builtin_count = hybrid_rag.ensure_indexed()
    managed_count = sum(
        chunk_count(current(doc))
        for doc in catalog().values()
        if not doc.get("archived") and doc.get("roles") and doc.get("versions") and doc.get("active")
    )
    return builtin_count + managed_count


def document_status(text: str) -> str:
    """Only the header can mark a document pending. Uploading cannot approve it."""
    header = re.split(r"(?m)^##\s", text[:1000], maxsplit=1)[0]
    for line in header.splitlines()[:12]:
        line = line.strip(" \t>*#-\ufeff").replace("**", "")
        if re.search(r"^(?:(?:文档)?状态|生效日期|status)\s*[:：].*(?:草稿|草案|待审|待.*审核|待确认|未生效|draft|pending)"
                     r"|^(?:草稿|草案|待审核|未生效|征求意见稿|draft)\b|[（(【\[](?:草稿|草案|draft)[）)】\]]", line, re.I):
            return "草稿，待核实"
    return "生效状态待核实"


@lru_cache(maxsize=256)
def _legacy_status(path: Path, stamp: int) -> str:
    return document_status(json.loads(path.read_text("utf-8"))["text"])


def recheck_hits(result: dict, user: UserContext) -> dict:
    """Filter by current permissions and exact version, including after a slow tool call."""
    if not any(h["chunk_id"].startswith("kb_") for h in result["hits"]):
        return result
    allowed = {current(d)["key"]: current(d) for d in catalog().values()
               if user.explicit_identity and not d["archived"] and visible(d, user)}
    hits = []
    for hit in result["hits"]:
        key = hit["chunk_id"].partition("#")[0]
        if not key.startswith("kb_"):
            hits.append(hit)
        elif key in allowed:
            path = root() / f"{key}.json"
            try:
                stamp = path.stat().st_mtime_ns
                status = allowed[key].get("document_status") or _legacy_status(path, stamp)
            except (FileNotFoundError, ValueError):
                continue
            hits.append({**hit, "document_version": key, "document_status": status})
    return {**result, "hits": hits, "found": bool(hits),
            "stale": bool(result.get("stale") or len(hits) != len(result["hits"]))}


def search_library(query: str, user: UserContext, top_k: int = 4, *, include_stale: bool = False) -> dict:
    if not user.explicit_identity:
        return hybrid_rag.search(query, top_k=top_k)
    docs = [doc for doc in catalog().values() if not doc["archived"] and visible(doc, user)]
    extra = [chunk for doc in docs for chunk in load_chunks(doc, current(doc))]
    result = hybrid_rag.search(query, top_k=top_k, extra=extra)
    result = recheck_hits(result, user)
    if not include_stale:
        result.pop("stale", None)
    return result


def new_version(doc: dict, filename: str, text: str, user: UserContext) -> dict:
    if settings.rag_online_demo:
        raise HTTPException(409, '在线演示快照只读')
    from .milvus_store import publish_vectors

    digest = hashlib.sha256(text.encode()).hexdigest()
    if doc["versions"] and current(doc)["digest"] == digest:
        raise HTTPException(409, "正文与当前版本一致，无需重复发布")
    pieces = split_text(doc["title"], text)
    number = len(doc["versions"]) + 1
    key = f"kb_{doc['id']}_v{number}_{digest[:12]}"
    version = {
        "key": key, "number": number, "digest": digest, "filename": filename,
        "chunks": len(pieces), "created": datetime.now(timezone.utc).isoformat(),
        "author": user.display_name, "index": "local",
        "document_status": document_status(text),
    }
    if hybrid_rag._use_milvus():
        try:
            vector_collection = publish_vectors(to_chunks(doc, version, pieces))
        except Exception as exc:
            raise HTTPException(503, "向量写入失败，当前版本未变。请检查 Milvus 和本地 BGE 后重试") from exc
        version["vector_collection"] = vector_collection
        version["index"] = "milvus"
    atomic_write(root() / f"{key}.json", {"text": text, "pieces": pieces})
    doc["versions"].append(version)
    doc["active"] = number
    return version
