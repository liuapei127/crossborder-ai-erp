from __future__ import annotations

import hashlib
import hmac
import time
from dataclasses import dataclass, replace
from app.core.config import settings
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

    def require_scenario(self, scenario: str) -> None:
        modules = {'profit_attribution': 'finance', 'smart_replenishment': 'procurement',
                   'morning_brief': 'ai_workbench', 'supplier_evaluation': 'procurement',
                   'inventory_health': 'inventory', 'logistics_eta_risk': 'logistics',
                   'sales_anomaly': 'sales', 'return_insights': 'rma', 'ad_diagnosis': 'ads',
                   'listing_optimization': 'catalog', 'product_enrichment': 'catalog'}
        required = [modules.get(scenario, 'ai_workbench')]
        if scenario == 'ad_diagnosis':
            required.append('inventory')
        if scenario in {'morning_brief', 'global_copilot'}:
            required.extend(['inventory', 'ads', 'finance'])
        for module in required:
            if f'{self.role}:{scenario}:{module}' not in settings.cross_domain:
                self.require_module_access(module)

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


def session_user(authorization: str | None, db: Session) -> UserContext:
    key = settings.identity_secret.strip().encode()
    if (settings.demo_mode or settings.database_target == "demo" or len(key) < 32
            or settings.app_env not in {"production", "test"}):
        raise HTTPException(503, "正式身份服务未配置或环境冲突")
    denied = HTTPException(401, "身份失效，请重新登录")
    if not authorization or not authorization.startswith("Bearer "):
        raise denied
    parts = authorization[7:].split(".")
    if len(parts) != 4 or not authorization.isascii():
        raise denied
    uid, role, expiry, digest = parts
    message = f"erp:{settings.app_env}:{uid}.{role}.{expiry}"
    if (not hmac.compare_digest(hmac.new(key, message.encode(), hashlib.sha256).hexdigest(), digest)
            or not expiry.isdecimal() or len(expiry) > 11 or not time.time() < int(expiry) <= time.time()+3600):
        raise denied
    user = db.get(User, uid)
    permission = db.get(RolePermission, role)
    if not user or user.status != "active" or user.role != role or not permission:
        raise denied
    return employee_context(user, permission)


def scheduled_user(identity: str, db: Session) -> UserContext:
    user = db.get(User, identity)
    permission = db.get(RolePermission, user.role) if user else None
    if not user or user.status != "active" or not permission:
        raise PermissionError("任务未授权")
    return employee_context(user, permission)


def get_current_user(
    x_demo_user: str | None = Header(default=None, alias="X-Demo-User"),
    db: Session = Depends(get_db),
    authorization: str | None = Header(default=None),
) -> UserContext:
    if not settings.local_demo:
        return session_user(authorization if isinstance(authorization, str) else None, db)
    user = find_employee(db, "u-admin" if x_demo_user is None else x_demo_user)
    if not user or user.status != "active":
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "该员工账号已停用或无效，请联系系统管理员")
    return replace(employee_context(user, db.get(RolePermission, user.role)), explicit_identity=x_demo_user is not None)
