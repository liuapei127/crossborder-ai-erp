"""Retry and audit handling shared by immutable user-entered records."""
from datetime import timedelta, timezone
from hashlib import sha256
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.audit import write_audit_log


def business_time(value):
    # SQLite drops offsets when reading UTC timestamps back.
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone(timedelta(hours=8)))


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)
    request_key: str = Field(min_length=1, max_length=80)


def change_fields(user, payload: Change, resource: str, prefix: str):
    content = resource + "\n" + payload.model_dump_json()
    return dict(id=f"{prefix}-{uuid4().hex[:12].upper()}", request_key=payload.request_key,
                author_id=user.user_id, author=user.display_name,
                fingerprint=sha256(content.encode()).hexdigest())


def replay(db, model, fields):
    row = db.scalar(select(model).where(model.request_key == fields["request_key"]))
    if row and (row.author_id != fields["author_id"] or row.fingerprint != fields["fingerprint"]):
        raise HTTPException(409, "请求键已用于其他记录，请刷新后重试")
    return row


def commit_change(db, row, action, resource, fields):
    db.add(row)
    write_audit_log(db, user_id=row.author_id, action=action, resource_type=row.__tablename__,
                    resource_id=resource, detail=row.id)
    try:
        db.commit()
        return row
    except IntegrityError as exc:
        db.rollback()
        previous = replay(db, type(row), fields)
        if previous:
            return previous
        raise HTTPException(409, "已有新版本，请刷新后重试") from exc
