from __future__ import annotations

"""跨部门产品整改协同单（由产品经理 PM 发起、指派并复核结案；执行岗位各自提交回执）。"""

from datetime import datetime, timezone
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import desc, select, update
from sqlalchemy.orm import Session, selectinload

from app.core.audit import write_audit_log
from app.core.database import get_db
from app.core.security import UserContext, get_current_user
from app.domains.system.router import create_handoff_todo
from app.models.entities import CoordinationCase, CoordinationTask, HandoffTodo, SKU, utcnow

router = APIRouter(prefix="/api/system/coordination", tags=["跨部门产品协同"])

ALLOWED_TARGET_ROLES = {"operator", "ads_specialist", "buyer", "sales_cs", "warehouse", "finance"}
ROLE_DEFAULTS: dict[str, tuple[str, str, str | None]] = {
    "operator": ("店铺运营", "catalog", None),
    "ads_specialist": ("广告专员", "ads", "keywords"),
    "buyer": ("采购专员", "procurement", None),
    "sales_cs": ("销售客服", "rma", None),
    "warehouse": ("仓库主管", "inventory", None),
    "finance": ("财务专员", "finance", None),
}


def seed_coordination(db: Session) -> None:
    if db.get(CoordinationCase, "coord-a100"):
        return
    created = datetime(2026, 12, 11, 9, 30, tzinfo=timezone.utc)
    case = CoordinationCase(
        id="coord-a100",
        case_no="COORD-A100",
        sku_code="SKU-A100",
        title="尺寸退货联动",
        source_agent="Agent 10",
        owner_role="pm",
        status="open",
        created_by="u-pm",
        created_at=created,
        tasks=[
            CoordinationTask(
                id="ctask-a100-1",
                seq=1,
                title="Listing 改图核查",
                target_role="operator",
                assignee_name="张薇 · 店铺运营(美区)",
                target_module="catalog",
                target_tab=None,
                hint="SKU-A100 · 核对多站点 Listing 尺寸与五点说明",
            ),
            CoordinationTask(
                id="ctask-a100-2",
                seq=2,
                title="广告否词复核",
                target_role="ads_specialist",
                assignee_name="林晓 · 广告专员(美区)",
                target_module="ads",
                target_tab="keywords",
                hint="核查高耗零转化词并提交否词草稿",
            ),
            CoordinationTask(
                id="ctask-a100-3",
                seq=3,
                title="采购补货跟进",
                target_role="buyer",
                assignee_name="李浩 · 采购与供应链",
                target_module="procurement",
                target_tab=None,
                hint="结合退货与库龄核对下批次建议补货量",
            ),
        ],
    )
    db.add(case)


class CoordinationInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)


class NewTaskInput(CoordinationInput):
    title: str = Field(min_length=2, max_length=120)
    target_role: str = Field(min_length=2, max_length=32)
    assignee_name: str | None = Field(default=None, min_length=1, max_length=64)
    target_module: str | None = Field(default=None, max_length=32)
    target_tab: str | None = Field(default=None, max_length=48)
    hint: str = Field(default="", max_length=200)


class CreateCaseBody(CoordinationInput):
    sku_code: str = Field(min_length=2, max_length=64)
    title: str = Field(min_length=2, max_length=160)
    source_agent: str = Field(default="Agent 10", max_length=48)
    tasks: list[NewTaskInput] | None = None


class ReceiptBody(CoordinationInput):
    note: str = Field(min_length=2, max_length=500)


class AssignBody(CoordinationInput):
    assignee_name: str = Field(min_length=1, max_length=64)


class CloseCaseBody(CoordinationInput):
    note: str = Field(default="", max_length=500)


def _is_pm_coordinator(user: UserContext) -> bool:
    return user.role == "pm" and user.can_do_action("coordinate")


def _has_receipt(task: CoordinationTask) -> bool:
    # Old records can be marked done even though the trimmed receipt is empty.
    return task.status == "done" and len((task.receipt_note or "").strip()) >= 2


def _serialize_case(case: CoordinationCase, user: UserContext) -> dict:
    tasks = sorted(case.tasks, key=lambda t: t.seq)
    done_count = sum(_has_receipt(t) for t in tasks)
    all_done = len(tasks) > 0 and done_count == len(tasks)
    next_task = next((t for t in tasks if not _has_receipt(t)), None)
    can_manage = _is_pm_coordinator(user)
    return {
        "id": case.id,
        "case_no": case.case_no,
        "sku_code": case.sku_code,
        "title": case.title,
        "source_agent": case.source_agent,
        "owner_role": case.owner_role,
        "status": case.status,
        "done_count": done_count,
        "total_count": len(tasks),
        "all_done": all_done,
        "next_assignee": next_task.assignee_name if next_task else None,
        "next_task_title": next_task.title if next_task else None,
        "can_manage": can_manage,
        "can_close": can_manage and case.status == "open" and all_done,
        "created_by": case.created_by,
        "closed_by": case.closed_by,
        "closed_note": case.closed_note,
        "closed_at": case.closed_at.isoformat() if case.closed_at else None,
        "created_at": case.created_at.isoformat() if case.created_at else None,
        "tasks": [
            {
                "id": t.id,
                "seq": t.seq,
                "title": t.title,
                "target_role": t.target_role,
                "assignee_name": t.assignee_name,
                "target_module": t.target_module,
                "target_tab": t.target_tab,
                "hint": t.hint,
                "status": "done" if _has_receipt(t) else "pending",
                "receipt_note": t.receipt_note,
                "completed_by": t.completed_by,
                "completed_at": t.completed_at.isoformat() if t.completed_at else None,
                "can_submit_receipt": case.status == "open" and user.role == t.target_role,
                "can_assign": can_manage and case.status == "open",
            }
            for t in tasks
        ],
    }


def _load_case(db: Session, case_id: str) -> CoordinationCase:
    stmt = (
        select(CoordinationCase)
        .options(selectinload(CoordinationCase.tasks))
        .where((CoordinationCase.id == case_id) | (CoordinationCase.case_no == case_id))
    )
    case = db.scalars(stmt).first()
    if not case:
        raise HTTPException(status_code=404, detail=f"协同单不存在: {case_id}")
    return case


@router.get("")
def list_coordination_cases(
    db: Session = Depends(get_db),
    user: UserContext = Depends(get_current_user),
):
    rows = (
        db.scalars(
            select(CoordinationCase)
            .options(selectinload(CoordinationCase.tasks))
            .order_by(desc(CoordinationCase.created_at))
        )
        .all()
    )
    see_all = user.role in {"pm", "approver", "admin"}
    visible = [
        c
        for c in rows
        if see_all or any(t.target_role == user.role for t in c.tasks)
    ]
    return {
        "demo": True,
        "can_create": _is_pm_coordinator(user),
        "items": [_serialize_case(c, user) for c in visible],
    }


@router.post("")
def create_coordination_case(
    body: CreateCaseBody,
    db: Session = Depends(get_db),
    user: UserContext = Depends(get_current_user),
):
    if not _is_pm_coordinator(user):
        raise HTTPException(status_code=403, detail="仅产品经理 (PM) 且具备产品协同权限可发起跨部门整改单")
    sku_code = body.sku_code.strip().upper()
    if not db.scalar(select(SKU.id).where(SKU.sku_code == sku_code)):
        raise HTTPException(status_code=404, detail=f"SKU 不存在: {sku_code}")

    task_specs = body.tasks or [
        NewTaskInput(title="Listing 改图与文案核查", target_role="operator", hint=f"{sku_code} 核对详情页与规格描述"),
        NewTaskInput(title="广告否词与投放复核", target_role="ads_specialist", hint=f"{sku_code} 复核低效搜索词与投放节奏"),
        NewTaskInput(title="采购补货与品控跟进", target_role="buyer", hint=f"{sku_code} 核对下批次采购与质检要求"),
    ]
    case_id = f"coord-{uuid.uuid4().hex[:8]}"
    case_no = f"COORD-{sku_code.replace('SKU-', '')}-{uuid.uuid4().hex[:4].upper()}"
    tasks: list[CoordinationTask] = []
    for idx, spec in enumerate(task_specs, 1):
        if spec.target_role not in ALLOWED_TARGET_ROLES:
            raise HTTPException(status_code=400, detail=f"不支持的执行岗位: {spec.target_role}")
        default_name, default_mod, default_tab = ROLE_DEFAULTS[spec.target_role]
        tasks.append(
            CoordinationTask(
                id=f"ctask-{uuid.uuid4().hex[:8]}",
                seq=idx,
                title=spec.title.strip(),
                target_role=spec.target_role,
                assignee_name=(spec.assignee_name or default_name).strip(),
                target_module=(spec.target_module or default_mod).strip(),
                target_tab=spec.target_tab if spec.target_tab is not None else default_tab,
                hint=spec.hint.strip(),
            )
        )

    case = CoordinationCase(
        id=case_id,
        case_no=case_no,
        sku_code=sku_code,
        title=body.title.strip(),
        source_agent=body.source_agent.strip() or "Agent 10",
        owner_role="pm",
        status="open",
        created_by=user.user_id,
        tasks=tasks,
    )
    db.add(case)
    for t in tasks:
        create_handoff_todo(
            db,
            title=f"{case_no} {t.title}（PM 指派）",
            target_role=t.target_role,
            target_module=t.target_module,
            target_tab=t.target_tab,
            ref_type="coordination",
            ref_id=case_no,
            source_role=user.role,
            source_user_id=user.user_id,
        )
    write_audit_log(
        db,
        user_id=user.user_id,
        action="coordination.create",
        resource_type="coordination_case",
        resource_id=case.case_no,
        detail=f"{sku_code} {case.title}（{len(tasks)} 项子任务）",
    )
    db.commit()
    db.refresh(case)
    return _serialize_case(_load_case(db, case.id), user)


@router.post("/{case_id}/tasks/{task_id}/receipt")
def submit_task_receipt(
    case_id: str,
    task_id: str,
    body: ReceiptBody,
    db: Session = Depends(get_db),
    user: UserContext = Depends(get_current_user),
):
    case = _load_case(db, case_id)
    if case.status != "open":
        raise HTTPException(status_code=400, detail="协同单已结案，不可再修改回执")
    task = next((t for t in case.tasks if t.id == task_id), None)
    if not task:
        raise HTTPException(status_code=404, detail=f"协同子任务不存在: {task_id}")
    if user.role != task.target_role:
        raise HTTPException(
            status_code=403,
            detail=f"该子任务仅限执行岗位 {task.target_role} 登记回执，禁止跨岗位代填",
        )

    task.status = "done"
    task.receipt_note = body.note.strip()
    task.completed_by = user.user_id
    task.completed_at = utcnow()

    db.execute(
        update(HandoffTodo)
        .where(
            HandoffTodo.ref_type == "coordination",
            HandoffTodo.ref_id == case.case_no,
            HandoffTodo.target_role == user.role,
            HandoffTodo.status == "open",
        )
        .values(status="done", is_read=True, resolved_at=utcnow())
    )

    all_done = all(_has_receipt(t) for t in case.tasks)
    if all_done:
        create_handoff_todo(
            db,
            title=f"{case.case_no} 全部子任务已回执，请产品经理 (PM) 复核结案",
            target_role="pm",
            target_module="ai_workbench",
            target_tab="agents",
            ref_type="coordination",
            ref_id=case.case_no,
            source_role=user.role,
            source_user_id=user.user_id,
        )

    write_audit_log(
        db,
        user_id=user.user_id,
        action="coordination.task_receipt",
        resource_type="coordination_task",
        resource_id=task.id,
        detail=f"{case.case_no} #{task.seq} {task.title}: {task.receipt_note}",
    )
    db.commit()
    return _serialize_case(_load_case(db, case.id), user)


@router.patch("/{case_id}/tasks/{task_id}/assign")
def assign_task(
    case_id: str,
    task_id: str,
    body: AssignBody,
    db: Session = Depends(get_db),
    user: UserContext = Depends(get_current_user),
):
    if not _is_pm_coordinator(user):
        raise HTTPException(status_code=403, detail="仅产品经理 (PM) 可调整协同子任务负责人")
    case = _load_case(db, case_id)
    if case.status != "open":
        raise HTTPException(status_code=400, detail="协同单已结案，不可再改派")
    task = next((t for t in case.tasks if t.id == task_id), None)
    if not task:
        raise HTTPException(status_code=404, detail=f"协同子任务不存在: {task_id}")

    old_name = task.assignee_name
    task.assignee_name = body.assignee_name.strip()
    write_audit_log(
        db,
        user_id=user.user_id,
        action="coordination.task_assign",
        resource_type="coordination_task",
        resource_id=task.id,
        detail=f"{case.case_no} #{task.seq} 负责人 {old_name} -> {task.assignee_name}",
    )
    db.commit()
    return _serialize_case(_load_case(db, case.id), user)


@router.post("/{case_id}/close")
def close_coordination_case(
    case_id: str,
    body: CloseCaseBody,
    db: Session = Depends(get_db),
    user: UserContext = Depends(get_current_user),
):
    if not _is_pm_coordinator(user):
        raise HTTPException(
            status_code=403,
            detail="跨部门产品协同单仅限产品经理 (PM) 复核结案，系统管理员与其他岗位不可代批",
        )
    case = _load_case(db, case_id)
    if case.status != "open":
        raise HTTPException(status_code=400, detail="协同单已结案，不可重复结案")
    if not case.tasks:
        raise HTTPException(status_code=400, detail="协同单没有执行任务，暂不可结案")
    pending = [t.title for t in case.tasks if not _has_receipt(t)]
    if pending:
        raise HTTPException(
            status_code=400,
            detail=f"尚有未登记回执的子任务（{'、'.join(pending)}），暂不可结案",
        )

    case.status = "closed"
    case.closed_by = user.user_id
    case.closed_note = body.note.strip() or "PM 已复核全部执行回执，确认闭环结案"
    case.closed_at = utcnow()

    db.execute(
        update(HandoffTodo)
        .where(
            HandoffTodo.ref_id == case.case_no,
            HandoffTodo.target_role == "pm",
            HandoffTodo.status == "open",
        )
        .values(status="done", is_read=True, resolved_at=utcnow())
    )
    write_audit_log(
        db,
        user_id=user.user_id,
        action="coordination.close",
        resource_type="coordination_case",
        resource_id=case.case_no,
        detail=case.closed_note,
    )
    db.commit()
    return _serialize_case(_load_case(db, case.id), user)
