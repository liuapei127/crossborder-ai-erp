from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.models.entities import AuditLog


def write_audit_log(
    db: Session,
    *,
    user_id: str,
    action: str,
    resource_type: str,
    resource_id: str,
    result: str = "success",
    detail: str | None = None,
    trace_id: str | None = None,
) -> AuditLog:
    log = AuditLog(
        id=f"aud-{uuid.uuid4().hex[:12]}",
        user_id=user_id,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        result=result,
        detail=detail,
        trace_id=trace_id or f"tr-{uuid.uuid4().hex[:12]}",
        created_at=datetime.now(timezone.utc),
    )
    db.add(log)
    return log
