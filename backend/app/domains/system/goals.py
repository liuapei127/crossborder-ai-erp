"""V2.14's December period is independent of the rolling seven-day ledger."""
import re
import unicodedata
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field
from sqlalchemy import select

from app.core.changes import Change, business_time, change_fields, commit_change, replay
from app.core.database import get_db
from app.core.security import get_current_user
from app.models.entities import GoalVersion

router = APIRouter(prefix="/api/system/goals", tags=["目标管理"])

# store, unit, opening target, cumulative through Dec 11, scenario band
GOALS = {
    "US": ("store-amz-us", "USD", 200000, 77000, 10000),
    "UK": ("store-amz-uk", "GBP", 60000, 18700, 0),
    "A500": ("store-amz-us", "件", 100, 0, 0),
}


def seed_goals(db):
    for key, (_, unit, amount, _, _) in GOALS.items():
        pk = "202612-" + key
        if not db.get(GoalVersion, pk):
            db.add(GoalVersion(id=pk, goal=key, unit=unit, version=10, amount=amount,
                               reason="12 月期初目标", author="管理员", author_id="u-admin",
                               request_key=pk, fingerprint="seed", created_at=datetime(2026, 12, 1, tzinfo=timezone.utc)))


class Publish(Change):
    version: int = Field(strict=True, ge=10)
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    reason: str = Field(min_length=1, max_length=120)


def history(db, key):
    store, unit, _, done, band = GOALS[key]
    rows = db.scalars(select(GoalVersion).where(GoalVersion.goal == key).order_by(GoalVersion.version)).all()
    if not rows:
        raise HTTPException(409, "缺少期初目标")
    avg = (Decimal(done) / 11).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return dict(id=key, store_id=store, unit=unit, done=done, band=band,
                average=float(avg) if unit != "件" else None,
                forecast=float(round(Decimal(done) * 31 / 11, 2)) if unit != "件" else None,
                versions=[dict(version=r.version, amount=float(r.amount), reason=r.reason,
                               author=r.author, at=business_time(r.created_at)) for r in rows])


@router.get("")
def list_goals(db=Depends(get_db), user=Depends(get_current_user)):
    if not user.can_access_module("dashboard") or not user.can_view_money:
        raise HTTPException(403, "无权查看经营目标")
    return {"demo": True, "items": [history(db, key) for key, g in GOALS.items() if user.can_access_store(g[0])]}


@router.post("/{key}")
def publish(key: str, data: Publish, db=Depends(get_db), user=Depends(get_current_user)):
    if user.role != "admin" or not user.can_access_module("dashboard"):
        raise HTTPException(403, "仅管理员可发布目标")
    if key not in GOALS:
        raise HTTPException(404, "目标不存在")
    store, unit, *_ = GOALS[key]
    if not user.can_access_store(store):
        raise HTTPException(403, "未授权店铺")
    fields = change_fields(user, data, key, "GOAL")
    if replay(db, GoalVersion, fields):
        return history(db, key)
    if unit == "件" and data.amount != int(data.amount):
        raise HTTPException(422, "件数必须为正整数")
    if key != "UK" and re.search(r"英国|英镑|英区|UK|GBP|A[ -]?400|EX-002|£|FBA-INB-20261201",
                                 unicodedata.normalize("NFKC", data.reason), re.I):
        raise HTTPException(422, "请仅填写本站依据")
    current = db.scalar(select(GoalVersion.version).where(GoalVersion.goal == key)
                        .order_by(GoalVersion.version.desc()).limit(1))
    if current != data.version:
        raise HTTPException(409, "目标已有新版本，请刷新并核对后发布")
    row = GoalVersion(**fields, goal=key, version=current + 1, unit=unit, amount=data.amount, reason=data.reason)
    commit_change(db, row, "dashboard.goal.publish", key, fields)
    return history(db, key)
