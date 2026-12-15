from __future__ import annotations

from pathlib import Path
from typing import Generator

from sqlalchemy import create_engine, event, inspect
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import settings
from app.core.db_access import MYSQL_DEMO, MYSQL_MAIN, MYSQL_TEST, mysql_url, require_identity


if settings.app_env == "test":
    url = mysql_url(settings.database_url, MYSQL_TEST)
elif settings.database_target == "demo":
    url = mysql_url(settings.demo_database_url, MYSQL_DEMO)
else:
    url = make_url(settings.database_url)
    if url.get_backend_name() == "mysql":
        url = mysql_url(settings.database_url, MYSQL_MAIN)
is_sqlite = url.get_backend_name() == "sqlite"
if is_sqlite and url.database:
    Path(url.database).parent.mkdir(parents=True, exist_ok=True)

connect_args = {"check_same_thread": False} if is_sqlite else {}
engine_kwargs = {"echo": False, "future": True, "connect_args": connect_args}
if not is_sqlite:
    engine_kwargs.update({"pool_pre_ping": True, "pool_recycle": 1800, "isolation_level": "READ COMMITTED"})
engine = create_engine(url, hide_parameters=True, **engine_kwargs)

if engine.dialect.name == "mysql":
    @event.listens_for(engine, "checkout")
    def _verify_mysql_session(connection, _record, _proxy):
        cursor = connection.cursor()
        try:
            cursor.execute("SELECT DATABASE(), SUBSTRING_INDEX(CURRENT_USER(), '@', 1)")
            require_identity(engine.url.database, *cursor.fetchone())
        finally:
            cursor.close()

if is_sqlite:
    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    import app.models.entities  # noqa: F401

    if engine.dialect.name == "mysql":
        missing = set(Base.metadata.tables) - set(inspect(engine).get_table_names())
        if missing:
            raise RuntimeError("请由数据库管理员补齐缺失的 MySQL 表：" + ", ".join(sorted(missing)))
    else:
        Base.metadata.create_all(bind=engine)
