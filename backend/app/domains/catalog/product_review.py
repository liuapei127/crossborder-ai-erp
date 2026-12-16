"""Explicit local SKU edits, anchored in the caller's saved analysis and an atomic SKU version."""
import json
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.ai.agents.catalog.product_enrichment.extract import EDITABLE, LABELS, parse
from app.ai.agents.catalog.product_enrichment.facts import authorize, snapshot, too_light
from app.core.audit import write_audit_log
from app.models.entities import AIAnalysis, AuditLog, SKU
from .listing_optimization.facts import digest

ACTION = "catalog.product_review"


class Manual(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    value: str = Field(min_length=1, max_length=120)
    proof: str = Field(min_length=4, max_length=120)


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    trace_id: str = Field(pattern=r"^tr-[a-f0-9]{12}$")
    fields: list[str] = Field(max_length=5)
    manual: dict[str, Manual] = Field(default_factory=dict, max_length=5)
    confirmed: bool


def compact(response):
    """Bound audit TEXT. Save only comparison data needed to validate a later review."""
    report = response.product_analysis
    if not report:
        return response
    fields = {}
    for key in EDITABLE:
        f = report["fields"][key]
        sources = [e for e in f["evidence"] if e["kind"] not in ("master", "listing")
                   and e["value"] == f["candidate"] and not e["issue"]]
        sources.sort(key=lambda e: e["kind"] != "measurement")
        fields[key] = dict(adoptable=f["adoptable"], candidate=f["candidate"],
                           proof=sources[0] if sources else None)
    stored = {k: report[k] for k in ("sku_id", "sku_code", "store_id", "fingerprint")}
    stored.update(fields=fields, report_hash=digest(report))
    return response.model_copy(update={"product_analysis": stored, "evidence": [], "findings": []})


def history(scope, sku_id):
    authorize(scope.user)
    sku = scope.db.get(SKU, sku_id)
    if not sku:
        raise HTTPException(404, "商品不存在")
    scope.require_sku(sku)
    rows = scope.db.scalars(select(AuditLog).where(AuditLog.action == ACTION, AuditLog.resource_id == sku_id)
                           .order_by(AuditLog.created_at.desc(), AuditLog.id.desc()))
    items = []
    for row in rows:
        item = json.loads(row.detail)
        if item["store_id"] and not scope.user.can_access_store(item["store_id"]):
            continue
        if row.user_id != scope.user.user_id and scope.user.role != "admin":
            item.pop("proof")
        items.append(dict(**item, trace_id=row.trace_id, created=row.created_at.isoformat(), author=row.user_id))
    return dict(demo=True, items=items)


def confirm(scope, sku_id, body):
    db, user = scope.db, scope.user
    authorize(user)
    selected = set(body.fields)
    if (not body.confirmed or len(selected) != len(body.fields) or not selected
            or selected - EDITABLE or body.manual.keys() - selected):
        raise HTTPException(422, "请明确确认允许修改的规格字段")
    trace = db.scalar(select(AIAnalysis).where(AIAnalysis.scenario == "product_enrichment",
                                              AIAnalysis.trace_id == body.trace_id, AIAnalysis.user_id == user.user_id))
    if not trace:
        raise PermissionError("请使用本人授权的商品核查记录")
    from app.ai.chat_history import require_review_scope
    require_review_scope(trace, user)
    analysis = json.loads(trace.response_json)
    report = analysis.get("product_analysis")
    if not report or report["sku_id"] != sku_id:
        raise HTTPException(409, "分析与目标不一致")
    sku, now = snapshot(db, user, report["sku_code"], report["store_id"], lock=True)
    if sku.id != sku_id:
        raise HTTPException(409, "商品已变化")
    receipt = "pr-" + digest(body.trace_id)[:32]
    prior = db.get(AuditLog, receipt, with_for_update=True)
    token = digest(body.model_dump())
    if prior:
        if json.loads(prior.detail)["request"] != token:
            raise HTTPException(409, "本轮已确认，请重新核查")
        return dict(demo=True, version=receipt, replay=True)
    if (datetime.now(timezone.utc) - trace.created_at.replace(tzinfo=timezone.utc) > timedelta(hours=24)
            or report["fingerprint"] != now["fingerprint"]
            or analysis["data_as_of"] != datetime.now().date().isoformat()):
        raise HTTPException(409, "凭证过期、范围或主档已变，请重新核查")
    specs = now["specs"].copy()
    before, after, proof = {}, {}, {}
    for k in sorted(selected):
        f = report["fields"][k]
        if k in body.manual:
            entry = body.manual[k]
            value, issue = parse(k, entry.value)
            if issue:
                raise HTTPException(422, LABELS[k] + " · " + issue)
            proof[k] = dict(kind="manual", excerpt=entry.value, position=entry.proof)
        else:
            if not f["adoptable"] or not f["proof"] or f["candidate"] != f["proof"]["value"]:
                raise HTTPException(422, LABELS[k] + " 无一致依据，请补充人工复核凭证")
            value = f["candidate"]
            proof[k] = f["proof"]
        if specs.get(k) == value:
            raise HTTPException(422, LABELS[k] + " 未变化")
        if k == "product_cm" and specs.get(k) is not None:
            raise HTTPException(409, "已有产品实测，请在实测入口复核更正")
        before[k], after[k], specs[k] = specs.get(k), value, value
    if selected & {"weight_g", "net_weight_g"}:
        weights = [specs.get(k) for k in ("weight_g", "net_weight_g")]
        if any(v is not None and (type(v) not in (float, int) or v <= 0) for v in weights):
            raise HTTPException(422, "请先核实原重量")
        if all(weights) and weights[0] < weights[1]:
            raise HTTPException(422, "单件毛重不能小于净重")
        if sku.carton_qty and sku.carton_weight_kg and too_light(sku.carton_weight_kg, max(v or 0 for v in weights), sku.carton_qty):
            raise HTTPException(422, "单件重量与外箱总重冲突")
    changes = json.dumps(specs, ensure_ascii=False)
    record = json.dumps(dict(before=before, after=after, proof=proof, request=token, version=receipt,
                             store_id=report["store_id"]), ensure_ascii=False)
    if max(len(changes.encode()), len(record.encode())) > 65000:
        raise HTTPException(422, "记录过长，请分次处理")
    changed = db.execute(update(SKU).where(SKU.id == sku_id, SKU.status == sku.status,
                                           SKU.specs_json == sku.specs_json).values(specs_json=changes))
    if changed.rowcount != 1:
        raise HTTPException(409, "主档已变化，请刷新")
    log = write_audit_log(db, user_id=user.user_id, resource_type="sku", resource_id=sku_id, action=ACTION,
                          trace_id=body.trace_id, detail=record)
    log.id = receipt
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "版本已更新，请刷新历史") from None
    return dict(demo=True, version=receipt, replay=False)
