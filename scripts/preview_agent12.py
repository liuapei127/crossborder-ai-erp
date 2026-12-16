"""Serve a disposable Agent 12 demo from the local production build (loopback only)."""
import argparse
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=5182)
    parser.add_argument("--rolling", action="store_true", help="只在新建临时库中将样本销售日滚动至昨天")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    dist = root / "frontend" / "dist"
    if not (dist / "index.html").is_file():
        parser.error("先在 frontend 执行 pnpm.cmd run build")
    sys.path.insert(0, str(root / "backend"))
    with TemporaryDirectory(prefix="agent12-preview-") as temp:
        db_file = (Path(temp) / "preview.db").as_posix()
        os.environ.update(
            AGENT12_AMAZON_STORE="", AGENT12_AMAZON_CLIENT_SECRET="", AGENT12_AMAZON_REFRESH_TOKEN="",
            AGENT12_EASYPOST_KEY="", AGENT12_FREIGHT_URL="", AGENT12_FREIGHT_TOKEN="",
            DATABASE_TARGET="configured", DATABASE_URL="sqlite:///" + db_file,
            DEMO_DATABASE_URL="", APP_ENV="demo", RAG_BACKEND="local",
            KNOWLEDGE_DIR=str(Path(temp) / "knowledge"), REDIS_URL="", DASHSCOPE_API_KEY=" ",
        )
        import uvicorn
        from fastapi.staticfiles import StaticFiles
        from app.core.database import SessionLocal, engine, init_db
        from app.main import app
        from app.seed import seed_demo_data

        if engine.dialect.name != "sqlite" or engine.url.database != db_file:
            raise RuntimeError("拒绝在非临时数据库上启动预览")
        try:
            init_db()
            with SessionLocal() as db:
                seed_demo_data(db)
                if args.rolling:
                    # Only move the disposable seed timeline. Never modify the shared ERP database.
                    from datetime import date, timedelta
                    from sqlalchemy import select, func
                    from app.models.entities import SalesOrder, PurchaseOrder, Shipment, FbaShipmentPlan

                    latest = db.scalar(select(func.max(SalesOrder.order_date)))
                    delta = date.today() - timedelta(days=1) - latest
                    for model, fields in (
                        (SalesOrder, ("order_date", "created_at", "delivered_at")),
                        (PurchaseOrder, ("order_date", "expected_date")),
                        (Shipment, ("planned_eta", "estimated_eta")),
                        (FbaShipmentPlan, ("planned_eta",)),
                    ):
                        for row in db.scalars(select(model)):
                            for field in fields:
                                value = getattr(row, field)
                                if value:
                                    setattr(row, field, value + delta)
                    db.commit()
                    print(f"独立演示数据 · 销量样本滚动至 {latest + delta}，仅当前临时库有效", flush=True)
            app.mount("/", StaticFiles(directory=dist, html=True), name="agent12-preview")
            uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False)
        finally:
            engine.dispose()


if __name__ == "__main__":
    main()
