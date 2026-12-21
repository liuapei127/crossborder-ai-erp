"""Route all application connections to the dedicated MySQL test database."""

import os

import pytest
from sqlalchemy import event, text

from app.core.db_access import MYSQL_TEST, mysql_url, require_identity
from tests.database_config import DatabaseConfig

os.environ["DATABASE_URL"] = DatabaseConfig().test_database_url
os.environ["DEMO_DATABASE_URL"] = ""
os.environ["DATABASE_TARGET"] = "configured"
os.environ["APP_ENV"] = "test"
# Do not inherit demo providers or share Redis windows from the developer's .env.
# Tests that exercise a specific transport set it explicitly.
os.environ.setdefault("MODEL_CHANNEL", "off")
os.environ.setdefault("DASHSCOPE_API_KEY", "")
# Keep the local demo's optional intent router out of baseline tests.
os.environ.setdefault("COPILOT_DEMO_ROUTER", "false")
os.environ["REDIS_URL"] = ""
# Keep configured live providers outside isolated test runs.
for key in ("AMAZON_STORE", "AMAZON_CLIENT_SECRET", "AMAZON_REFRESH_TOKEN", "EASYPOST_KEY", "FREIGHT_URL", "FREIGHT_TOKEN"):
    os.environ["AGENT12_" + key] = ""

# Import only after routing. Refuse a cached engine from an earlier app import.
from app.core.database import Base, SessionLocal, engine, init_db  # noqa: E402

if engine.url != mysql_url(os.environ["DATABASE_URL"], MYSQL_TEST):
    raise RuntimeError("Test engine does not match TEST_DATABASE_URL")
require_identity(MYSQL_TEST, engine.url.database, engine.url.username)


def _check_owner(connection, name, owner):
    with connection.cursor() as cursor:
        cursor.execute("SELECT IS_USED_LOCK(%s)", (name,))
        if cursor.fetchone()[0] != owner:
            raise RuntimeError("测试库会话锁已丢失，拒绝继续访问，请重新运行 pytest")


@pytest.fixture(scope="session", autouse=True)
def test_schema():
    # Direct SessionLocal users and API tests share the same database.
    params = {"name": f"{MYSQL_TEST}:pytest"}
    with engine.connect() as guard:
        # Physically close on exit, even if lock acquisition or cleanup fails.
        guard.detach()
        if guard.scalar(text("SELECT GET_LOCK(:name, 600)"), params) != 1:
            pytest.fail("未能取得独立测试库的重置锁，已取消本次数据库测试")
        owner = guard.scalar(text("SELECT CONNECTION_ID()"))

        def check_lock(connection, _record, _proxy):
            _check_owner(connection, params["name"], owner)

        event.listen(engine, "checkout", check_lock)
        try:
            init_db()
            yield
        finally:
            event.remove(engine, "checkout", check_lock)
            if not guard.invalidated:
                guard.execute(text("SELECT RELEASE_LOCK(:name)"), params)


@pytest.fixture(autouse=True)
def isolated_ai_memory():
    """Keep rate limits and conversation history active within each test only."""
    from app.ai.memory import reset_memory_cache

    reset_memory_cache()
    yield
    reset_memory_cache()


@pytest.fixture
def fresh_demo_db(test_schema):
    from app.seed import seed_demo_data

    def reset():
        # Clear children first, retaining MySQL foreign-key enforcement.
        with SessionLocal() as db:
            for table in reversed(Base.metadata.sorted_tables):
                db.execute(table.delete())
            seed_demo_data(db)

    reset()
    return reset


@pytest.fixture
def finance_without_sales(fresh_demo_db):
    """Exercise the restricted finance role independently of the local demo's menu grants."""
    from app.models.entities import RolePermission

    with SessionLocal() as db:
        role = db.get(RolePermission, "finance")
        before = role.allowed_modules
        role.allowed_modules = ",".join(m for m in before.split(",") if m.strip() != "sales")
        db.commit()
    try:
        yield
    finally:
        with SessionLocal() as db:
            db.get(RolePermission, "finance").allowed_modules = before
            db.commit()
