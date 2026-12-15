import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select

from app import seed
from app.core.config import settings
from app.core.db_access import MYSQL_DEMO, mysql_url
from app.core.database import Base, SessionLocal, engine
from app.main import app
from app.models.entities import SKU, User


def test_empty_sku_startup_preserves_other_tables_and_leaves_empty_db_empty(test_schema):
    with SessionLocal() as db:
        for table in reversed(Base.metadata.sorted_tables):
            db.execute(table.delete())
        db.commit()

    writes = []

    def record_writes(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().split()[0].upper() in {"DROP", "TRUNCATE", "DELETE", "UPDATE", "INSERT"}:
            writes.append(statement.split()[0])

    for has_user in (False, True):
        if has_user:
            with SessionLocal() as db:
                db.add(User(id="preserve", username="only-user", display_name="Keep", role="admin"))
                db.commit()
        event.listen(engine, "before_cursor_execute", record_writes)
        try:
            with TestClient(app) as client:
                assert client.get("/api/health").status_code == 200
        finally:
            event.remove(engine, "before_cursor_execute", record_writes)
        assert not writes
        with SessionLocal() as db:
            assert db.scalar(select(func.count(SKU.id))) == 0
            assert db.scalar(select(func.count(User.id))) == int(has_user)
            if has_user:
                assert db.get(User, "preserve").username == "only-user"


def test_admin_cannot_reset_non_demo_database(fresh_demo_db, monkeypatch):
    monkeypatch.setattr(settings, "app_env", "demo")
    with TestClient(app) as client:
        assert not client.get("/api/health").json()["demo_reset_allowed"]
        response = client.post("/api/system/reset-demo-data", headers={"X-Demo-User": "u-admin"})
        assert response.status_code == 403
    with SessionLocal() as db:
        with pytest.raises(PermissionError):
            seed.initialize_empty_demo(db)
        assert db.scalar(select(func.count(SKU.id))) == 5


def test_reset_rolls_back_on_seed_failure(fresh_demo_db, monkeypatch):
    def fail(db):
        assert db.scalar(select(func.count(User.id))) == 0
        raise RuntimeError("seed interrupted")

    monkeypatch.setattr(seed, "demo_reset_allowed", lambda db: True)
    monkeypatch.setattr(seed, "seed_demo_data", fail)
    with pytest.raises(RuntimeError, match="seed interrupted"), SessionLocal() as db:
        seed.reset_and_seed(db)
    with SessionLocal() as db:
        assert db.get(User, "u-admin")
        assert db.scalar(select(func.count(SKU.id))) == 5
        with pytest.raises(ValueError, match="已有数据"):
            seed.initialize_empty_demo(db)


def test_mysql_demo_url():
    url = mysql_url("mysql+pymysql://erp_demo:p%40ss@localhost/crossborder_erp_demo?charset=utf8mb4", MYSQL_DEMO)
    assert url.database == "crossborder_erp_demo"
    assert url.password == "p@ss"
    assert url.query["charset"] == "utf8mb4"
    for wrong in ("", "sqlite:///erp.db", "mysql://erp_demo:p@localhost/crossborder_erp_test",
                  "mysql://erp_demo:p@localhost/crossborder_erp_demo?db=crossborder_erp"):
        with pytest.raises(ValueError):
            mysql_url(wrong, MYSQL_DEMO)
