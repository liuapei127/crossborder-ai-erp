from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Iterable

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.models.entities import RolePermission, User

MODULES = ("dashboard", "catalog", "procurement", "sales", "inventory", "logistics",
           "ads", "finance", "rma", "ai_workbench", "system")
ACTIONS = ("final", "download", "ops", "listing", "ads", "purchase", "stock", "refund", "coordinate")
ALIASES = {"buyer": "u-buyer", "warehouse": "u-warehouse", "finance": "u-finance", "pm": "u-pm"}


@dataclass(frozen=True)
class UserContext:
    user_id: str
    username: str
    display_name: str
    role: str
    allowed_store_ids: tuple[str, ...]  # empty tuple with role=='admin' means all
    allowed_warehouse_ids: tuple[str, ...]

    job_title: str = ""
    home_module: str = "dashboard"
    allowed_modules: tuple[str, ...] = ()
    allowed_actions: tuple[str, ...] = ()
    sop_hint: str = ""
    explicit_identity: bool = True

    @property
    def can_view_cost(self) -> bool:
        return self.role in {"admin", "approver", "buyer", "finance", "pm"}

    @property
    def can_view_money(self) -> bool:
        return self.role != "warehouse"

    def can_access_module(self, module: str) -> bool:
        return module in self.allowed_modules

    def require_module_access(self, module: str) -> None:
        if not self.can_access_module(module):
            raise PermissionError(f"当前岗位无权访问模块 {module}")

    def can_do_action(self, action: str) -> bool:
        return action in self.allowed_actions

    def require_action(self, action: str) -> None:
        if not self.can_do_action(action):
            raise PermissionError(f"当前岗位无权执行操作 {action}")

    def can_access_store(self, store_id: str) -> bool:
        if self.role == "admin" or "*" in self.allowed_store_ids:
            return True
        return store_id in self.allowed_store_ids

    def can_access_warehouse(self, warehouse_id: str) -> bool:
        if self.role == "admin" or "*" in self.allowed_warehouse_ids:
            return True
        return warehouse_id in self.allowed_warehouse_ids

    def require_store_access(self, store_id: str) -> None:
        if not self.can_access_store(store_id):
            raise PermissionError(f"当前账号 {self.display_name} 无权访问店铺 {store_id}")

    def require_warehouse_access(self, warehouse_id: str) -> None:
        if not self.can_access_warehouse(warehouse_id):
            raise PermissionError(f"当前账号 {self.display_name} 无权访问仓库 {warehouse_id}")

    def require_roles(self, roles: Iterable[str]) -> None:
        if self.role not in set(roles):
            raise PermissionError(f"角色 {self.role} 无权执行此操作，需要角色：{', '.join(roles)}")


def _split_scope(raw: str | None) -> tuple[str, ...]:
    if not raw:
        return ()
    return tuple(item.strip() for item in raw.split(",") if item.strip())


def find_employee(db: Session, token: str) -> User | None:
    token = token.strip()
    user = db.get(User, token) or db.scalar(select(User).where(User.username == token))
    if user is None and token in ALIASES:
        user = db.get(User, ALIASES[token])
    return user


def employee_context(user: User, permission: RolePermission | None) -> UserContext:
    admin = user.role == "admin"
    return UserContext(
        user_id=user.id, username=user.username, display_name=user.display_name,
        role=user.role, job_title=user.job_title,
        home_module=permission.home_module if permission else user.home_module,
        allowed_store_ids=_split_scope(user.allowed_store_ids),
        allowed_warehouse_ids=_split_scope(user.allowed_warehouse_ids),
        allowed_modules=MODULES if admin else _split_scope(permission.allowed_modules if permission else None),
        allowed_actions=ACTIONS if admin else _split_scope(permission.allowed_actions if permission else None),
        sop_hint=permission.sop_hint if permission else "",
    )


def get_current_user(
    x_demo_user: str | None = Header(default=None, alias="X-Demo-User"),
    db: Session = Depends(get_db),
) -> UserContext:
    user = find_employee(db, "u-admin" if x_demo_user is None else x_demo_user)
    if not user or user.status != "active":
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "该员工账号已停用或无效，请联系系统管理员")
    return replace(employee_context(user, db.get(RolePermission, user.role)), explicit_identity=x_demo_user is not None)
