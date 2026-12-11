from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.models.entities import User


@dataclass(frozen=True)
class UserContext:
    user_id: str
    username: str
    display_name: str
    role: str  # admin | buyer | operator | warehouse | finance
    allowed_store_ids: tuple[str, ...]  # empty tuple with role=='admin' means all
    allowed_warehouse_ids: tuple[str, ...]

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


def get_current_user(
    x_demo_user: str | None = Header(default="u-leader", alias="X-Demo-User"),
    db: Session = Depends(get_db),
) -> UserContext:
    """
    Demo RBAC & Data-Scope Authentication.
    Reads X-Demo-User header (defaults to u-leader) from the users table so the frontend
    can switch roles live to test store/warehouse isolation and approval permissions.
    Never falls back to admin when an unknown user id is passed.
    """
    user_id = (x_demo_user or "u-leader").strip()
    user = db.get(User, user_id)
    if not user or user.status != "active":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"无效或已停用的用户身份: {user_id}",
        )
    return UserContext(
        user_id=user.id,
        username=user.username,
        display_name=user.display_name,
        role=user.role,
        allowed_store_ids=_split_scope(user.allowed_store_ids),
        allowed_warehouse_ids=_split_scope(user.allowed_warehouse_ids),
    )
