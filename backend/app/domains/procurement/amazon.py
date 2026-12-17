"""Opt-in Amazon SP-API Reports. One server-bound marketplace per seller token."""
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import io
import json
import logging
import re
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select
from . import service
from .guards import PlanConflict

from app.core.audit import write_audit_log
from app.core.config import settings
from app.core.database import SessionLocal
from app.core.security import employee_context
from app.models.entities import AuditLog, Store, User
from .sales_feed import MAX_SIZE, Report, ingest, require_admin

LOG = logging.getLogger(__name__)
SITES = {"US": ("na", "ATVPDKIKX0DER"), "UK": ("eu", "A1F83G8C2ARO7P"), "DE": ("eu", "A1PA6795UKMFR9")}
REPORT = "GET_FLAT_FILE_ALL_ORDERS_DATA_BY_ORDER_DATE_GENERAL"
JOB = "procurement.amazon_report"


def enabled():
    return all((settings.agent12_amazon_store, settings.agent12_amazon_client_id,
                settings.agent12_amazon_client_secret, settings.agent12_amazon_refresh_token,
                settings.agent12_amazon_user))


def content(client, doc):
    url = doc["url"]
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.username or not (parts.hostname or "").endswith(
            (".amazonaws.com", ".amazon.com", ".cloudfront.net"))):
        raise ValueError("无效报告下载地址")
    data = bytearray()
    # The presigned host must not receive LWA credentials.
    with client.stream("GET", url) as response:
        response.raise_for_status()
        for block in response.iter_bytes():
            data.extend(block)
            if len(data) > MAX_SIZE:
                raise ValueError("报告过大")
    if doc.get("compressionAlgorithm") == "GZIP":
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
            data = stream.read(MAX_SIZE + 1)
    elif doc.get("compressionAlgorithm"):
        raise ValueError("未知压缩格式")
    if len(data) > MAX_SIZE:
        raise ValueError("报告过大")
    return data.decode("utf-8-sig")


def request(client, site, job, now):
    region, market = SITES[site]
    base = f"https://sellingpartnerapi-{region}.amazon.com/reports/2021-06-30/"
    token = client.post("https://api.amazon.com/auth/o2/token", data=dict(grant_type="refresh_token",
        client_id=settings.agent12_amazon_client_id, client_secret=settings.agent12_amazon_client_secret,
        refresh_token=settings.agent12_amazon_refresh_token)).raise_for_status().json()["access_token"]
    headers = {"x-amz-access-token": token, "User-Agent": "ProcurementERP/1.0 (Language=Python)"}
    if not job:
        payload = dict(reportType=REPORT, marketplaceIds=[market],
                       dataStartTime=(now - timedelta(days=30)).isoformat(), dataEndTime=now.isoformat())
        key = client.post(base + "reports", headers=headers, json=payload).raise_for_status().json()["reportId"]
        if not re.fullmatch("[a-zA-Z0-9_-]{1,128}", key):
            raise ValueError("无效报告编号")
        return {"state": "pending", "report": key, "coverage_start": (now - timedelta(days=29)).date().isoformat(),
                "coverage_end": (now - timedelta(days=1)).date().isoformat()}, None
    progress = client.get(base + "reports/" + job, headers=headers).raise_for_status().json()
    if progress["processingStatus"] in ("IN_QUEUE", "IN_PROGRESS"):
        return None, None
    if (progress["processingStatus"] != "DONE" or progress["reportType"] != REPORT
            or progress["marketplaceIds"] != [market]):
        raise ValueError("报告生成失败或店铺不匹配")
    key = progress["reportDocumentId"]
    if not re.fullmatch("[a-zA-Z0-9_.-]{1,256}", key):
        raise ValueError("无效文档编号")
    doc = client.get(base + "documents/" + key, headers=headers).raise_for_status().json()
    return {"state": "done"}, content(client, doc)


def run_sync(db, user, store, now, manual=False):
    require_admin(user)
    user.require_store_access(store.id)
    if not enabled() or store.id != settings.agent12_amazon_store or store.status != "active":
        raise ValueError("此店铺尚未配置自动同步或已停用")
    # Serialize retries and share the outstanding report across scheduler slots.
    db.get(Store, store.id, with_for_update=True, populate_existing=True)
    slot = int(now.timestamp()) // 21600
    record = db.get(AuditLog, "sync-" + hashlib.sha256(store.id.encode()).hexdigest()[:30],
                    populate_existing=True)
    state = json.loads(record.detail) if record else {}
    same_slot = state.get("slot") == slot
    if state.get("state") == "done" and same_slot and not manual:
        return state
    if state.get("state") in ("failed", "retry") and same_slot and not manual:
        if state["attempts"] >= 3 or now.timestamp() < state.get("retry_at", 0):
            return state
    attempts = state.get("attempts", 0) if same_slot else 0
    try:
        # The fixed demo validates complete sales days against the procurement
        # clock. Keep leases, retry deadlines and audit timestamps on real UTC.
        report_time = datetime.combine(service.decision_day(), now.timetz()) if settings.local_demo else now
        with httpx.Client(timeout=12, follow_redirects=False) as client:
            info, text = request(client, store.marketplace, state.get("report"), report_time)
        if info is None:
            info = dict(state, state="pending", attempts=0, error=None)
        if text is not None:
            with db.begin_nested():
                info["summary"] = ingest(db, user, Report(store_id=store.id, tsv=text, confirm=True,
                    coverage_start=state.get("coverage_start"), coverage_end=state.get("coverage_end")), "amazon")
        state = dict(info, slot=slot)
    except (ValueError, KeyError, TypeError, OSError, EOFError, httpx.HTTPError) as exc:
        if isinstance(exc, httpx.HTTPStatusError):
            error = f"渠道返回 HTTP {exc.response.status_code}"
        elif isinstance(exc, httpx.HTTPError):
            error = "渠道连接中断或超时"
        elif isinstance(exc, PlanConflict) or (type(exc) is ValueError and str(exc).startswith(("第 ", "报告", "需要 Amazon", "无效", "未知", "完整报告"))):
            error = str(exc)[:200]
        else:
            error = "报告结构或编码异常"
        attempts += 1
        state.update(state="retry" if attempts < 3 else "failed", attempts=attempts, slot=slot,
                     error=error, retry_at=now.timestamp() + 300 * min(attempts, 3))
        if error == "报告生成失败或店铺不匹配":
            state.pop("report", None)
    if not record:
        record = write_audit_log(db, user_id=user.user_id, action=JOB, resource_type="store", resource_id=store.id)
        record.id = "sync-" + hashlib.sha256(store.id.encode()).hexdigest()[:30]
    record.detail = json.dumps(state)
    record.result = "failed" if state["state"] in ("failed", "retry") else "success"
    record.created_at = now
    db.flush()
    return state


def tick():
    if not enabled():
        return
    with SessionLocal() as db:
        try:
            employee = db.get(User, settings.agent12_amazon_user)
            store = db.get(Store, settings.agent12_amazon_store)
            if not employee or employee.status != "active" or not store:
                raise ValueError("同步身份或店铺不可用")
            run_sync(db, employee_context(employee, None), store, datetime.now(timezone.utc))
            db.commit()
        except Exception:
            db.rollback()
            LOG.warning("Agent 12 销量同步事务失败，请核对账号和数据库状态")


def status(db, user, store_id):
    require_admin(user)
    user.require_store_access(store_id)
    log = db.scalar(select(AuditLog).where(AuditLog.action == JOB, AuditLog.resource_id == store_id)
                    .order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(1))
    last = db.scalar(select(AuditLog).where(AuditLog.action == "procurement.sales_import",
        AuditLog.resource_id == store_id).order_by(AuditLog.created_at.desc()).limit(1))
    details = json.loads(log.detail) if log else {}
    return dict(error=details.get("error"), attempts=details.get("attempts", 0), demo=True, enabled=enabled() and store_id == settings.agent12_amazon_store,
                state=json.loads(log.detail)["state"] if log else None, updated=log.created_at if log else None,
                last=json.loads(last.detail) if last else None)
