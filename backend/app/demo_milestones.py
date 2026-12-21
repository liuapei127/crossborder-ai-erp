"""Optional, versioned import of operational dates absent from the legacy demo schema."""

import json
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select

from app.core.config import settings
from app.models.entities import AuditLog

BATCH = "demo-operations-20261211-v1"
ACTION = "demo.operations.import"
SNAPSHOT = date(2026, 12, 11)


def enabled():
    return settings.local_demo and (
        settings.database_target == "demo" or settings.app_env == "test"
    )


def milestones(db, kind, visible_ids):
    """Keys are obtained from already permission-filtered domain rows."""
    if not enabled():
        return {}
    detail = db.scalar(
        select(AuditLog.detail).where(
            AuditLog.id == BATCH,
            AuditLog.action == ACTION,
            AuditLog.result == "success",
        )
    )
    if not detail:
        return {}
    src = json.loads(detail).get(kind, {})
    return {key: src[key] for key in visible_ids if key in src}


def workflow_date(day):
    # Staff actions use actual UTC timestamps, independent of the demo inventory replay.
    if enabled():
        return datetime.now(timezone(timedelta(hours=8))).date()
    return day
