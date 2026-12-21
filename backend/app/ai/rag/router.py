from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Form, HTTPException, Query, UploadFile
from filelock import FileLock, Timeout
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import write_audit_log
from app.core.database import get_db
from app.core.security import UserContext, get_current_user
from app.models.entities import RolePermission
from . import library as lib
from .hybrid_rag import hybrid_rag

router = APIRouter(prefix="/api/ai/knowledge/documents", tags=["知识库管理"])


def employee(user: UserContext = Depends(get_current_user)):
    if not user.explicit_identity:
        raise HTTPException(401, "请选择员工身份")
    return user


def admin(user: UserContext = Depends(employee)):
    if lib.settings.rag_online_demo:
        raise HTTPException(409, '在线演示知识库只读')
    if user.role != "admin":
        raise HTTPException(403, "仅管理员可维护知识库")
    return user


def role_map(db: Session):
    return dict(db.execute(select(RolePermission.role, RolePermission.title)).all())


def checked_roles(values: list[str], db: Session):
    roles = sorted(set(values))
    if roles != ["*"] and (not roles or not set(roles) <= role_map(db).keys()):
        raise HTTPException(422, "请选择全部岗位或至少一个有效岗位")
    return roles


def require_doc(docs: dict, doc_id: str, user: UserContext) -> dict:
    doc = docs.get(doc_id)
    if doc is None or not lib.visible(doc, user):
        raise HTTPException(404, "文档不存在或当前岗位不可见")
    return doc


@contextmanager
def editing(db: Session, user: UserContext, action: str, doc_id: str, revision: int):
    directory = lib.root()
    directory.mkdir(parents=True, exist_ok=True)
    try:
        with FileLock(str(directory / "publish.lock"), timeout=1):
            docs = lib.catalog()
            if action == "create":
                doc = {"id": doc_id, "revision": 0, "versions": [], "archived": False}
                docs[doc_id] = doc
            else:
                doc = require_doc(docs, doc_id, user)
                if doc["revision"] != revision:
                    raise HTTPException(409, "文档已变化，请刷新列表后再操作")
                if doc["archived"] and action != "restore":
                    raise HTTPException(409, "请先恢复归档文档")
            yield docs, doc
            doc["updated"] = datetime.now(timezone.utc).isoformat()
            doc["revision"] += 1
            audit = write_audit_log(
                db, user_id=user.user_id, action=f"knowledge.{action}",
                resource_type="knowledge_document", resource_id=doc_id,
                detail=f"V{doc['active']} · 操作序号 {doc['revision']} · 岗位 {','.join(doc['roles'])}",
            )
            audit.id = f"aud-{uuid4().hex}"
            db.flush()
            lib.publish_catalog(db, docs, audit.id)
    except Timeout:
        db.rollback()
        raise HTTPException(409, "已有文档正在处理，请稍后重试") from None
    except Exception:
        db.rollback()
        raise


@router.get("")
def documents(db: Session = Depends(get_db), user: UserContext = Depends(employee)):
    manage = user.role == "admin"
    items = [lib.summary(doc, manage) for doc in reversed(lib.catalog().values()) if lib.visible(doc, user)]
    for key, chunks in lib.manuals().items():
        items.append({
            "id": key, "title": Path(chunks[0].source_file).stem, "filename": chunks[0].source_file,
            "builtin": True, "roles": ["*"], "archived": False, "active": 1, "revision": 1,
            "chunks": len(chunks), "index": "builtin", "updated": None,
        })
    return {"demo": True, "items": items, "can_manage": manage, "roles": role_map(db) if manage else {},
            "backend": hybrid_rag.status(), "vector_enabled": hybrid_rag._use_milvus()}


@router.get("/{doc_id}")
def detail(doc_id: str, version: int | None = Query(None, ge=1), user: UserContext = Depends(employee)):
    versions = []
    text = None
    if doc_id in (builtins := lib.manuals()):
        if version not in (None, 1):
            raise HTTPException(404, "内置资料仅提供当前版本")
        chunks = builtins[doc_id]
    else:
        doc = require_doc(lib.catalog(), doc_id, user)
        if user.role != "admin" and version is not None and version != doc["active"]:
            raise HTTPException(403, "仅管理员可查看历史版本")
        if version and version > len(doc["versions"]):
            raise HTTPException(404, "版本不存在")
        chosen = doc["versions"][(version or doc["active"]) - 1]
        source = lib.read_version(chosen)
        text = source["text"]
        chunks = lib.load_chunks(doc, chosen) if lib.settings.rag_online_demo else lib.to_chunks(doc, chosen, source["pieces"])
        if user.role == "admin":
            versions = [dict({k: v[k] for k in ("number", "filename", "created", "author", "index")}, chunks=lib.chunk_count(v))
                        for v in reversed(doc["versions"])]
    return {"demo": True, "versions": versions, "text": text, "chunks": [
        {"id": c.chunk_id, "heading": c.heading, "content": c.content} for c in chunks
    ]}


@router.post("")
def upload(file: UploadFile, title: str = Form(min_length=1, max_length=80),
           roles: list[str] = Form(...), doc_id: str | None = Form(None), revision: int = Form(0, ge=0),
           db: Session = Depends(get_db), user: UserContext = Depends(admin)):
    name = file.filename or ""
    text = lib.read_text(name, file.file.read(lib.MAX_FILE + 1))
    title = title.strip()
    if not title or any(ord(c) < 32 for c in title):
        raise HTTPException(422, "请输入有效的文档标题")
    scope = checked_roles(roles, db)
    key = doc_id or uuid4().hex[:16]
    with editing(db, user, "version" if doc_id else "create", key, revision) as (docs, doc):
        if not doc_id:
            titles = {d["title"].casefold() for d in docs.values() if d is not doc}
            titles.update(Path(c[0].source_file).stem.casefold() for c in lib.manuals().values())
            if title.casefold() in titles:
                raise HTTPException(409, "同名文档已存在，请在原文档中上传新版或恢复归档")
            doc.update(title=title, roles=scope)
        elif title != doc["title"] or scope != doc["roles"]:
            raise HTTPException(409, "上传新版只替换正文，岗位请单独设置")
        lib.new_version(doc, name, text, user)
    return lib.summary(doc, True)


class Change(BaseModel):
    action: Literal["archive", "restore", "access", "activate", "reindex"]
    revision: int = Field(ge=1)
    version: int | None = Field(default=None, ge=1)
    roles: list[str] = Field(default_factory=list)


@router.patch("/{doc_id}")
def change(doc_id: str, body: Change, db: Session = Depends(get_db), user: UserContext = Depends(admin)):
    with editing(db, user, body.action, doc_id, body.revision) as (_, doc):
        if body.action == "access":
            doc["roles"] = checked_roles(body.roles, db)
        elif body.action in ("archive", "restore"):
            doc["archived"] = body.action == "archive"
        elif body.action == "activate":
            if not body.version or body.version > len(doc["versions"]):
                raise HTTPException(422, "请选择已有版本")
            doc["active"] = body.version
        elif body.action == "reindex":
            from .milvus_store import publish_vectors

            if not hybrid_rag._use_milvus():
                raise HTTPException(409, "当前环境未启用 Milvus")
            version = lib.current(doc)
            try:
                chunks = lib.load_chunks(doc, version)
                collection = publish_vectors(chunks)
            except Exception as exc:
                raise HTTPException(503, "重建失败，请检查 Milvus 和本地 BGE") from exc
            version["vector_collection"] = collection
            version["index"] = "milvus"
    return lib.summary(doc, True)
