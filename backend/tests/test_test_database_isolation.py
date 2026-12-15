import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.config import settings
from app.core.database import engine
from app.core.db_access import MYSQL_DEMO, MYSQL_MAIN, MYSQL_TEST, mysql_url, require_identity


@pytest.mark.parametrize("database,account", [
    (MYSQL_MAIN, "erp_app"), (MYSQL_DEMO, "erp_demo"), (MYSQL_TEST, "erp_test"),
])
def test_only_dedicated_account_is_accepted(database, account):
    for login in ["erp_app", "erp_demo", "erp_test", "root"]:
        source = f"mysql+pymysql://{login}:p%40ss@localhost/{database}?charset=utf8mb4"
        if login == account:
            assert mysql_url(source, database).password == "p@ss"
        else:
            with pytest.raises(ValueError):
                mysql_url(source, database)


@pytest.mark.parametrize("source", [
    "", "sqlite:///./data/erp_demo.db", "postgresql://localhost/crossborder_erp_test",
    "mysql://erp_test:p@localhost/crossborder_erp",
    "mysql://erp_test:p@localhost/crossborder_erp_demo",
    "mysql://erp_test:p@localhost/crossborder_erp_test?database=crossborder_erp",
    "mysql://erp_test:p@localhost/crossborder_erp_test?db=crossborder_erp",
    "mysql://erp_test:p@localhost/crossborder_erp_test?user=root",
    "mysql://erp_test:p@localhost/crossborder_erp_test?init_command=USE+crossborder_erp",
])
def test_reject_unsafe_test_configuration(source):
    with pytest.raises(ValueError):
        mysql_url(source, MYSQL_TEST)


@pytest.mark.parametrize("actual,login", [
    (None, "erp_test"), (MYSQL_MAIN, "erp_test"), (MYSQL_TEST, "root"), (MYSQL_TEST, "erp_demo"),
])
def test_reject_unexpected_database_or_login(actual, login):
    with pytest.raises(RuntimeError):
        require_identity(MYSQL_TEST, actual, login)


def test_application_uses_test_engine():
    assert settings.app_env == "test"
    assert not settings.demo_database_url
    assert engine.dialect.name == "mysql"
    with engine.connect() as conn:
        result = conn.exec_driver_sql("SELECT DATABASE(), SUBSTRING_INDEX(CURRENT_USER(), '@', 1)").one()
        assert result == (MYSQL_TEST, "erp_test")


def test_schema_guard_is_held_on_a_separate_connection():
    with engine.connect() as conn:
        held_elsewhere = conn.scalar(
            text("SELECT IS_USED_LOCK(:name) <> CONNECTION_ID()"), {"name": f"{MYSQL_TEST}:pytest"})
        assert held_elsewhere == 1


def test_competing_connection_cannot_reset():
    with engine.connect() as conn:
        conn.detach()
        assert conn.scalar(text("SELECT GET_LOCK(:name, 0)"), {"name": f"{MYSQL_TEST}:pytest"}) == 0


def test_lost_or_replaced_lock_blocks_access():
    from tests.conftest import _check_owner

    with engine.connect() as conn:
        owner = conn.scalar(text("SELECT CONNECTION_ID()"))
        for name in (f"{MYSQL_TEST}:unused:{owner}", f"{MYSQL_TEST}:pytest"):
            with pytest.raises(RuntimeError, match="会话锁已丢失"):
                _check_owner(conn.connection, name, owner)


@pytest.mark.parametrize("database", [MYSQL_MAIN, MYSQL_DEMO])
def test_mysql_denies_test_account_access_to_other_databases(database):
    with engine.connect() as conn, pytest.raises(DBAPIError) as error:
        conn.exec_driver_sql(f"SELECT id FROM `{database}`.users WHERE 1=0")
    assert error.value.orig.args[0] in {1044, 1142, 1143}
