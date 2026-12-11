from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.ai.gateway import router as ai_router
from app.ai.rag.hybrid_rag import hybrid_rag
from app.core.config import settings
from app.core.database import SessionLocal, get_db, init_db
from app.core.security import UserContext, get_current_user
from app.domains.catalog.router import router as catalog_router
from app.domains.finance_rma.router import router as finance_router
from app.domains.inventory.router import router as inventory_router
from app.domains.procurement.router import router as procurement_router
from app.domains.sales_ads.router import router as sales_ads_router
from app.models.entities import AuditLog, SKU, User
from app.seed import reset_and_seed


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    # Auto-seed on first startup if database is empty
    with SessionLocal() as db:
        sku_count = db.execute(select(func.count(SKU.id))).scalar() or 0
        if sku_count == 0:
            reset_and_seed(db)
    hybrid_rag.ensure_indexed()
    yield


app = FastAPI(
    title=settings.app_name,
    version="1.3.0",
    description="跨境电商 AI ERP 4 天 MVP 脚手架（FastAPI + LangChain + LangGraph + Hybrid RAG + Qwen）",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173", "*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount 5 domain routers + unified AI Gateway
app.include_router(catalog_router)
app.include_router(sales_ads_router)
app.include_router(inventory_router)
app.include_router(finance_router)
app.include_router(procurement_router)
app.include_router(ai_router)


@app.get("/api/health", tags=["系统基础"])
def health():
    return {
        "status": "ok",
        "demo": settings.demo_mode,
        "app_env": settings.app_env,
        "qwen_enabled": settings.qwen_enabled,
        "llm_model": settings.llm_model if settings.qwen_enabled else "deterministic-fallback",
        "rag_chunks": hybrid_rag.ensure_indexed(),
    }


@app.get("/api/system/users", tags=["系统基础"])
def list_demo_users(db: Session = Depends(get_db)):
    users = db.execute(select(User)).scalars().all()
    return {
        "demo": True,
        "items": [
            {
                "id": u.id,
                "username": u.username,
                "display_name": u.display_name,
                "role": u.role,
                "allowed_store_ids": u.allowed_store_ids,
                "allowed_warehouse_ids": u.allowed_warehouse_ids,
            }
            for u in users
        ],
    }


@app.get("/api/system/me", tags=["系统基础"])
def get_me(user: UserContext = Depends(get_current_user)):
    return {
        "demo": True,
        "user_id": user.user_id,
        "username": user.username,
        "display_name": user.display_name,
        "role": user.role,
        "allowed_store_ids": list(user.allowed_store_ids),
        "allowed_warehouse_ids": list(user.allowed_warehouse_ids),
    }


@app.get("/api/system/audit-logs", tags=["系统基础"])
def list_audit_logs(db: Session = Depends(get_db), _user: UserContext = Depends(get_current_user)):
    rows = db.execute(select(AuditLog).order_by(AuditLog.created_at.desc()).limit(40)).scalars().all()
    return {
        "demo": True,
        "items": [
            {
                "id": r.id,
                "user_id": r.user_id,
                "action": r.action,
                "resource_type": r.resource_type,
                "resource_id": r.resource_id,
                "result": r.result,
                "detail": r.detail,
                "trace_id": r.trace_id,
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
        ],
    }


@app.post("/api/system/reset-demo-data", tags=["系统基础"])
def api_reset_demo_data(user: UserContext = Depends(get_current_user)):
    if user.role != "admin":
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="仅组长/admin 角色允许重置演示数据")
    summary = reset_and_seed()
    return {"demo": True, "message": "演示数据库已重置", "summary": summary}
