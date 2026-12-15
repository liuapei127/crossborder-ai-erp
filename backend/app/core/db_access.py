"""MySQL account and schema pairs used by runtime processes."""

from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

MYSQL_MAIN = "crossborder_erp"
MYSQL_DEMO = "crossborder_erp_demo"
MYSQL_TEST = "crossborder_erp_test"
ACCOUNTS = {MYSQL_MAIN: "erp_app", MYSQL_DEMO: "erp_demo", MYSQL_TEST: "erp_test"}


def mysql_url(value: str, database: str) -> URL:
    account = ACCOUNTS[database]
    try:
        url = make_url(value)
    except (ArgumentError, ValueError):
        raise ValueError(f"Invalid MySQL URL for {database}") from None
    if (url.get_backend_name() != "mysql" or url.database != database
            or url.username != account or not url.password):
        raise ValueError(f"Expected MySQL account {account} for {database}")
    if {"database", "db", "user", "username", "password", "passwd", "init_command",
            "read_default_file", "read_default_group"} & url.query.keys():
        raise ValueError("MySQL options must not override account or database")
    return url


def require_identity(database: str, actual: str | None, account: str | None) -> None:
    if actual != database or account != ACCOUNTS[database]:
        raise RuntimeError(f"Unexpected MySQL database or account for {database}")
