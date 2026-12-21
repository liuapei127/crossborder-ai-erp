from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress

from fastapi import Depends, FastAPI, Response
from app.core.security import get_current_user
from fastapi.middleware.cors import CORSMiddleware

from app.ai.gateway import router as ai_router
from app.ai.agents.executive_brief import archive
from app.ai.memory import redis_status
from app.ai.rag.hybrid_rag import hybrid_rag
from app.ai.rag.library import total_chunks
from app.ai.rag.router import router as knowledge_router
from app.core.config import settings
from app.core.database import SessionLocal, engine, init_db
from app.domains.catalog.router import router as catalog_router
from app.domains.finance_rma.router import router as finance_router
from app.domains.inventory.router import router as inventory_router
from app.domains.procurement.router import router as procurement_router
from app.domains.procurement.watch import schedule
from app.domains.sales_ads.router import router as sales_ads_router
from app.domains.system.coordination import router as coordination_router
from app.domains.system.goals import router as goals_router
from app.domains.system.router import router as system_router
from app.seed import demo_reset_allowed


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Startup only creates missing tables. It never seeds or edits existing data.
    init_db()
    hybrid_rag.ensure_indexed()
    hybrid_rag.start_warmup()
    monitor = asyncio.create_task(hybrid_rag.monitor()) if hybrid_rag._use_milvus() else None
    patrol = asyncio.create_task(schedule()) if settings.app_env != "test" else None
    brief = asyncio.create_task(archive.schedule()) if patrol else None
    try:
        yield
    finally:
        if brief:
            brief.cancel()
            with suppress(asyncio.CancelledError):
                await brief
        if monitor:
            monitor.cancel()
            with suppress(asyncio.CancelledError):
                await monitor
        if patrol:
            patrol.cancel()
            with suppress(asyncio.CancelledError):
                await patrol
        hybrid_rag.close()


app = FastAPI(
    title=settings.app_name,
    version="1.3.0",
    description="跨境电商 AI ERP 4 天 MVP 脚手架（FastAPI + LangChain + LangGraph + Hybrid RAG + Qwen）",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5174",
        "http://127.0.0.1:5174",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "*",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

for router in (system_router, goals_router, coordination_router, catalog_router, sales_ads_router,
               inventory_router, finance_router, procurement_router, ai_router, archive.router, knowledge_router):
    app.include_router(router, dependencies=[] if settings.local_demo else [Depends(get_current_user)])


@app.get("/api/health", tags=["系统基础"])
def health():
    if not settings.local_demo:
        return {"status": "ok", "demo": False, "demo_reset_allowed": False, "qwen_enabled": settings.qwen_enabled,
                "model_status": settings.channel_status}
    with SessionLocal() as db:
        can_reset = demo_reset_allowed(db)
    return {
        "status": "ok",
        "database_backend": engine.dialect.name,
        "database_target": settings.database_target,
        "demo_reset_allowed": can_reset,
        "integrated_demo": settings.local_demo and settings.rag_online_demo and settings.copilot_demo_router,
        "demo": settings.local_demo,
        "model_status": settings.channel_status,
        "app_env": settings.app_env,
        "qwen_enabled": settings.qwen_enabled,
        "llm_model": settings.llm_model if settings.qwen_enabled else "deterministic-fallback",
        "rag_chunks": total_chunks(),
        "rag_backend": hybrid_rag.status(),
        "rag_warmup": hybrid_rag.warmup_status(),
        "rag_health": hybrid_rag.health(),
        "copilot_session_memory": True,
        "redis_backend": redis_status(),
    }


@app.get("/api/health/rag", tags=["系统基础"])
def rag_health(response: Response, require_ready: bool = False):
    if not settings.local_demo:
        return {"ready": bool(hybrid_rag.health().get("ready"))}
    """RAG 进程级指标。就绪检查可单独返回 503，不影响 ERP 存活检查。"""
    snapshot = hybrid_rag.health()
    response.headers["Cache-Control"] = "no-store"
    if require_ready and not snapshot["ready"]:
        response.status_code = 503
    return snapshot
