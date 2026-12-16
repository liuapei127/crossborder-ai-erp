from __future__ import annotations

from dataclasses import asdict
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session

from app.core.audit import write_audit_log
from app.core.database import get_db
from app.core.security import (
    ACTIONS, MODULES, UserContext, employee_context, find_employee, get_current_user,
)
from app.models.entities import AuditLog, HandoffTodo, RolePermission, Store, User, Warehouse, utcnow

router = APIRouter(prefix="/api/system", tags=["系统治理与交接箱"])


def create_handoff_todo(
    db: Session, *, title: str, target_module: str, ref_id: str,
    target_role: str | None = None, target_user_id: str | None = None,
    source_role: str = "system", source_user_id: str | None = None,
    todo_type: str = "review", detail: str = "", ref_type: str = "",
    target_tab: str | None = None, store_id: str | None = None, warehouse_id: str | None = None,
) -> HandoffTodo:
    """加入调用方的事务，由业务单据与交接记录一起提交。"""
    if not (target_role or target_user_id) or target_module not in MODULES:
        raise ValueError("交接必须指定接收人或岗位及有效模块")
    todo = HandoffTodo(
        id=f"todo-{uuid4().hex}", title=title, target_module=target_module, ref_id=ref_id,
        target_role=target_role, target_user_id=target_user_id, source_role=source_role,
        source_user_id=source_user_id, todo_type=todo_type, detail=detail, ref_type=ref_type,
        target_tab=target_tab, store_id=store_id, warehouse_id=warehouse_id,
    )
    db.add(todo)
    db.flush()
    return todo


def _visible(user: UserContext):
    conditions = [or_(
        HandoffTodo.target_user_id == user.user_id,
        and_(HandoffTodo.target_user_id.is_(None), HandoffTodo.target_role == user.role),
    )]
    for column, scope in ((HandoffTodo.store_id, user.allowed_store_ids),
                          (HandoffTodo.warehouse_id, user.allowed_warehouse_ids)):
        if user.role != "admin" and "*" not in scope:
            conditions.append(or_(column.is_(None), column.in_(scope)))
    return and_(*conditions)


def _profile(db, user):
    count = db.scalar(select(func.count()).select_from(HandoffTodo).where(
        _visible(user), HandoffTodo.is_read.is_(False)))
    from app.core.config import settings
    return {"demo": settings.local_demo, **asdict(user), "can_view_cost": user.can_view_cost,
            "can_view_money": user.can_view_money, "unread_todo_count": count}


def _admin(user: UserContext = Depends(get_current_user)):
    if user.role != "admin":
        raise HTTPException(403, "仅系统管理员可执行此操作")
    return user


class Login(BaseModel):
    username: str
    password: str


@router.post("/auth/login")
def login(body: Login, db: Session = Depends(get_db)):
    from app.core.config import settings
    if not settings.local_demo:
        raise HTTPException(403, "演示登录未开放")
    employee = find_employee(db, body.username)
    disabled = employee is not None and employee.status != "active"
    failed = not employee or disabled or employee.password != body.password
    uid = employee.id if employee else "unknown"
    write_audit_log(db, user_id=uid, action="system.login", resource_type="user", resource_id=uid,
                    result="denied" if failed else "success", detail="账号停用" if disabled else None)
    db.commit()
    if disabled:
        raise HTTPException(403, "该员工账号已停用，请联系系统管理员")
    if failed:
        raise HTTPException(401, "账号或密码错误")
    return _profile(db, employee_context(employee, db.get(RolePermission, employee.role)))


@router.post("/auth/logout")
def logout(db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    write_audit_log(db, user_id=user.user_id, action="system.logout", resource_type="user",
                    resource_id=user.user_id)
    db.commit()
    return {"demo": True, "ok": True}


@router.get("/me")
def get_me(db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    return _profile(db, user)


class EmployeeChanges(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: str | None = Field(default=None, min_length=1, max_length=64)
    role: str | None = None
    password: Annotated[str, StringConstraints(strip_whitespace=True, min_length=6, max_length=128)] | None = None
    status: Literal["active", "disabled"] | None = None
    allowed_store_ids: str | list[str] | None = None
    allowed_warehouse_ids: str | list[str] | None = None
    job_title: str | None = Field(default=None, max_length=64)


class NewEmployee(EmployeeChanges):
    username: str = Field(min_length=1, max_length=64, pattern=r"^\S+$")
    display_name: str = Field(min_length=1, max_length=64)
    role: str


def _values(raw: str | list[str]) -> list[str]:
    parts = raw.split(",") if isinstance(raw, str) else raw
    return list(dict.fromkeys(s.strip() for s in parts if s.strip()))


def _employee_item(employee, permission):
    ctx = employee_context(employee, permission)
    # 用户列表沿用 CSV 范围，登录和 /me 以数组返回。
    return {**asdict(ctx), "id": employee.id, "status": employee.status,
            "allowed_store_ids": employee.allowed_store_ids,
            "allowed_warehouse_ids": employee.allowed_warehouse_ids,
            "can_view_cost": ctx.can_view_cost, "can_view_money": ctx.can_view_money}


@router.get("/users")
def users(db: Session = Depends(get_db), _user: UserContext = Depends(get_current_user)):
    rows = db.execute(select(User, RolePermission).outerjoin(RolePermission, User.role == RolePermission.role))
    return {"demo": True, "items": [_employee_item(*row) for row in rows]}


def _save_employee(db, actor, employee, body, action):
    changes = body.model_dump(exclude_none=True)
    role = changes.get("role", employee.role)
    permission = db.get(RolePermission, role)
    if not permission:
        raise HTTPException(400, "角色不存在")
    if employee.id == "u-admin" and (changes.get("status") == "disabled" or role != "admin"):
        raise HTTPException(400, "不能停用或降级系统管理员")
    if "role" in changes:
        changes.setdefault("job_title", permission.title)
        changes["home_module"] = permission.home_module
    for key, model in (("allowed_store_ids", Store), ("allowed_warehouse_ids", Warehouse)):
        if key in changes:
            values = _values(changes[key])
            if values != ["*"] and set(values) - set(db.scalars(select(model.id))):
                raise HTTPException(400, "店铺或仓库范围无效")
            changes[key] = ",".join(values)
            if len(changes[key]) > 255:
                raise HTTPException(400, "授权范围过长")
    for key, value in changes.items():
        setattr(employee, key, value)
    db.add(employee)
    write_audit_log(db, user_id=actor.user_id, action=action, resource_type="user",
                    resource_id=employee.id, detail="更新字段 " + ", ".join(sorted(changes)))
    db.commit()
    return {"demo": True, **_employee_item(employee, permission)}


@router.post("/users")
def create_employee(body: NewEmployee, db: Session = Depends(get_db), actor: UserContext = Depends(_admin)):
    if find_employee(db, body.username):
        raise HTTPException(409, "账号已存在")
    employee = User(id=f"u-{uuid4().hex}", allowed_store_ids="", allowed_warehouse_ids="")
    return _save_employee(db, actor, employee, body, "system.user_create")


@router.patch("/users/{user_id}")
def update_employee(user_id: str, body: EmployeeChanges, db: Session = Depends(get_db),
                    actor: UserContext = Depends(_admin)):
    employee = db.get(User, user_id)
    if not employee:
        raise HTTPException(404, "员工不存在")
    return _save_employee(db, actor, employee, body, "system.user_update")


class RoleChanges(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allowed_modules: str | list[str] | None = None
    allowed_actions: str | list[str] | None = None
    home_module: str | None = None
    sop_hint: str | None = None


def _role_item(row):
    return {"role": row.role, "title": row.title, "home_module": row.home_module,
            "allowed_modules": _values(row.allowed_modules), "allowed_actions": _values(row.allowed_actions),
            "sop_hint": row.sop_hint, "updated_at": row.updated_at}


@router.get("/roles")
def roles(db: Session = Depends(get_db), _user: UserContext = Depends(get_current_user)):
    return {"demo": True, "items": [_role_item(row) for row in db.scalars(select(RolePermission))]}


@router.put("/roles/{role}")
def update_role(role: str, body: RoleChanges, db: Session = Depends(get_db),
                actor: UserContext = Depends(_admin)):
    row = db.get(RolePermission, role)
    if not row:
        raise HTTPException(404, "角色不存在")
    for key, options in (("allowed_modules", MODULES), ("allowed_actions", ACTIONS)):
        raw = getattr(body, key)
        if raw is not None:
            values = _values(raw)
            if set(values) - set(options):
                raise HTTPException(400, "模块或操作权限无效")
            setattr(row, key, ",".join(options if role == "admin" else values))
    modules = _values(row.allowed_modules)
    if not modules or (body.home_module is not None and body.home_module not in modules):
        raise HTTPException(400, "岗位首页必须在授权模块内")
    row.home_module = body.home_module or (row.home_module if row.home_module in modules else modules[0])
    if body.sop_hint is not None:
        row.sop_hint = body.sop_hint
    db.execute(update(User).where(User.role == role).values(home_module=row.home_module))
    write_audit_log(db, user_id=actor.user_id, action="system.role_update", resource_type="role",
                    resource_id=role, detail=f"模块 {row.allowed_modules}，操作 {row.allowed_actions}")
    db.commit()
    return {"demo": True, **_role_item(row)}


@router.get("/audit-logs")
def audit_logs(q: str | None = None, user_id: str | None = None, action_prefix: str | None = None,
               result: str | None = None, limit: int = Query(60, ge=1, le=200),
               db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    stmt = select(AuditLog, User).outerjoin(User, User.id == AuditLog.user_id)
    if user.role != "admin":
        stmt = stmt.where(AuditLog.user_id == user.user_id)
    if user_id:
        stmt = stmt.where(AuditLog.user_id == user_id)
    if action_prefix:
        stmt = stmt.where(AuditLog.action.startswith(action_prefix, autoescape=True))
    if result:
        stmt = stmt.where(AuditLog.result == result)
    if q:
        stmt = stmt.where(or_(*(c.icontains(q, autoescape=True) for c in (
            AuditLog.resource_id, AuditLog.detail, AuditLog.action, AuditLog.user_id))))
    rows = db.execute(stmt.order_by(AuditLog.created_at.desc()).limit(limit))
    return {"demo": True, "items": [
        {**{c.name: getattr(log, c.name) for c in AuditLog.__table__.columns},
         "actor_name": actor.display_name if actor else log.user_id,
         "actor_role": actor.role if actor else None} for log, actor in rows
    ]}


@router.get("/todos")
def todos(db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    rows = db.scalars(select(HandoffTodo).where(_visible(user)).order_by(
        (HandoffTodo.status == "open").desc(), HandoffTodo.created_at.desc())).all()
    return {"demo": True, "items": rows, "unread_count": sum(not t.is_read for t in rows),
            "open_count": sum(t.status == "open" for t in rows)}


@router.post("/todos/mark-all-read")
def mark_read(db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    result = db.execute(update(HandoffTodo).where(_visible(user), HandoffTodo.is_read.is_(False))
                        .values(is_read=True))
    db.commit()
    return {"ok": True, "marked_count": result.rowcount, **todos(db, user)}


@router.post("/todos/{todo_id}/resolve")
def resolve(todo_id: str, db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    todo = db.scalar(select(HandoffTodo).where(_visible(user), HandoffTodo.id == todo_id))
    if not todo:
        raise HTTPException(404, "待办不存在或无权访问")
    if todo.status != "done":
        todo.status, todo.is_read, todo.resolved_at = "done", True, utcnow()
        write_audit_log(db, user_id=user.user_id, action="system.todo_resolve",
                        resource_type="handoff_todo", resource_id=todo.id, detail=todo.ref_id)
        db.commit()
    return {"demo": True, "ok": True, "id": todo.id, "status": todo.status, "item": todo}


def _demo_only():
    from app.core.config import settings
    if not settings.local_demo:
        raise HTTPException(403, "演示重置未开放")


@router.post("/reset-demo-data", dependencies=[Depends(_demo_only)])
def reset_demo_data(_actor: UserContext = Depends(_admin), db: Session = Depends(get_db)):
    from app.seed import reset_and_seed

    try:
        summary = reset_and_seed(db)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    return {"demo": True, "message": "演示数据库已重置", "summary": summary}
