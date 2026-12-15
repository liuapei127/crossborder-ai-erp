from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import func, select

from app.ai.gateway import router as ai_router
from app.ai.rag.hybrid_rag import hybrid_rag
from app.ai.rag.router import router as knowledge_router
from app.ai.rag.library import total_chunks
from app.core.config import settings
from app.core.database import SessionLocal, init_db
from app.domains.catalog.router import router as catalog_router
from app.domains.finance_rma.router import router as finance_router
from app.domains.inventory.router import router as inventory_router
from app.domains.procurement.router import router as procurement_router
from app.domains.sales_ads.router import router as sales_ads_router
from app.domains.system.goals import router as goals_router
from app.domains.system.router import router as system_router
from app.models.entities import SKU
from app.seed import reset_and_seed, upgrade_demo


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    # Auto-seed on first startup if database is empty
    with SessionLocal() as db:
        sku_count = db.execute(select(func.count(SKU.id))).scalar() or 0
        if sku_count == 0:
            reset_and_seed(db)
        else:
            upgrade_demo(db)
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

app.include_router(system_router)
app.include_router(goals_router)
app.include_router(catalog_router)
app.include_router(sales_ads_router)
app.include_router(inventory_router)
app.include_router(finance_router)
app.include_router(procurement_router)
app.include_router(ai_router)
app.include_router(knowledge_router)


@app.get("/api/health", tags=["系统基础"])
def health():
    return {
        "status": "ok",
        "demo": settings.demo_mode,
        "app_env": settings.app_env,
        "qwen_enabled": settings.qwen_enabled,
        "llm_model": settings.llm_model if settings.qwen_enabled else "deterministic-fallback",
        "rag_chunks": total_chunks(),
        "rag_backend": hybrid_rag.status(),
    }
