"""Copy a read-only V2.14 SQLite snapshot to an empty MySQL demo database."""

import argparse
import sqlite3
from contextlib import closing
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from sqlalchemy import Date, DateTime, Numeric, create_engine, select

from app.core.config import settings
from app.core.db_access import MYSQL_DEMO, mysql_url, require_identity
from app.core.database import Base
import app.models.entities  # noqa: F401


def convert(column, value):
    if value is None:
        return None
    if isinstance(column.type, Numeric):
        return Decimal(str(value))
    if isinstance(column.type, DateTime):
        return datetime.fromisoformat(value)
    if isinstance(column.type, Date):
        return date.fromisoformat(value)
    return value


def read_snapshot(path: Path):
    rows = {}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        if [r[0] for r in db.execute("PRAGMA integrity_check")] != ["ok"] or db.execute(
            "PRAGMA foreign_key_check"
        ).fetchone():
            raise ValueError("SQLite 完整性或外键检查失败")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if tables != set(Base.metadata.tables):
            raise ValueError("快照表清单与当前模型不一致")
        for table in Base.metadata.sorted_tables:
            cursor = db.execute(f'SELECT * FROM "{table.name}"')
            columns = {field[0] for field in cursor.description}
            missing = set(table.c.keys()) - columns
            if columns - set(table.c.keys()) or (missing and not (
                table.name == "fba_shipment_plans" and missing == {"reject_reason"}
            )):
                raise ValueError(f"{table.name} 字段与当前模型不一致")
            rows[table.name] = [
                {col.name: convert(col, row[col.name]) if col.name in columns else None for col in table.c}
                for row in cursor
            ]
    return rows


def verify(connection, rows):
    for table in Base.metadata.sorted_tables:
        keys = [col.name for col in table.primary_key]

        def by_key(records):
            return {tuple(row[k] for k in keys): dict(row) for row in records}

        if by_key(connection.execute(select(table)).mappings()) != by_key(rows[table.name]):
            raise ValueError(f"{table.name} 逐行比对失败")


def migrate(path: Path, verify_only: bool):
    rows = read_snapshot(path)
    target = create_engine(mysql_url(settings.demo_database_url, MYSQL_DEMO), hide_parameters=True)
    with target.begin() as conn:
        require_identity(MYSQL_DEMO, *conn.exec_driver_sql(
            "SELECT DATABASE(), SUBSTRING_INDEX(CURRENT_USER(), '@', 1)"
        ).one())
        tables = dict(conn.exec_driver_sql(
            "SELECT TABLE_NAME, ENGINE FROM information_schema.tables WHERE TABLE_SCHEMA=DATABASE()"
        ).all())
        if set(tables) != set(rows) or set(tables.values()) != {"InnoDB"}:
            raise ValueError("目标表清单或存储引擎不符合要求")
        if not verify_only:
            if any(conn.execute(select(1).select_from(t).limit(1)).first() for t in Base.metadata.sorted_tables):
                raise ValueError("演示库已有数据，拒绝覆盖")
            for table in Base.metadata.sorted_tables:
                if rows[table.name]:
                    conn.execute(table.insert(), rows[table.name])
        verify(conn, rows)
    print(f"{MYSQL_DEMO}: {len(rows)} tables, {sum(map(len, rows.values()))} rows verified")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    migrate(args.snapshot, args.verify_only)
