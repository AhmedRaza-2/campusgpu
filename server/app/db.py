"""Database plumbing: engine, sessions, UTC datetime type.

SQLite note: every write transaction starts with BEGIN IMMEDIATE (behind an in-process
lock), so writers are serialised and each one sees the latest committed state. That is
what guarantees there is never a double booking. Read-only requests (GET) use a plain
BEGIN and never block anybody. For PostgreSQL we take an advisory lock inside scheduling
transactions instead (see scheduling.acquire_lock).
"""
from __future__ import annotations

import threading
from datetime import timezone

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.types import DateTime, TypeDecorator


class Base(DeclarativeBase):
    pass


class UTCDateTime(TypeDecorator):
    """Stores naive UTC, always returns timezone-aware UTC datetimes."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return value.replace(tzinfo=timezone.utc)


def upgrade_schema(engine: Engine) -> list[str]:
    """Add columns that newer versions introduced to tables of an existing database.

    create_all() creates missing tables but never alters existing ones. New columns are always
    nullable (or have a constant default), so adding them keeps every old row valid.
    """
    from sqlalchemy import inspect
    added = []
    with engine.begin() as conn:
        insp = inspect(conn)  # same connection: a second one would wait for the write lock we hold
        for table in Base.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            have = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in have:
                    continue
                ddl = f'ALTER TABLE {table.name} ADD COLUMN {col.name} {col.type.compile(engine.dialect)}'
                default = getattr(col.default, "arg", None)
                if isinstance(default, (int, str)) and not isinstance(default, bool):
                    ddl += f" DEFAULT {default!r}" if isinstance(default, str) else f" DEFAULT {default}"
                elif isinstance(default, bool):
                    ddl += f" DEFAULT {int(default)}"
                conn.exec_driver_sql(ddl)
                added.append(f"{table.name}.{col.name}")
        for table in Base.metadata.sorted_tables:  # indexes on the new columns
            for index in table.indexes:
                index.create(conn, checkfirst=True)
    return added


def make_engine(url: str) -> Engine:
    if url.startswith("sqlite"):
        engine = create_engine(
            url,
            connect_args={"check_same_thread": False, "timeout": 30},
            pool_size=20,
            max_overflow=40,
        )

        @event.listens_for(engine, "connect")
        def _on_connect(dbapi_conn, _record):
            dbapi_conn.isolation_level = None  # we emit BEGIN ourselves
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA synchronous=NORMAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA busy_timeout=30000")
            cur.close()

        # Writers queue on an in-process lock (wakes up the moment the previous writer commits)
        # instead of SQLite's busy handler, which polls with sleeps of up to 100 ms. Readers take
        # no lock at all: in WAL mode a plain BEGIN never blocks writers.
        write_lock = threading.Lock()

        @event.listens_for(engine, "begin")
        def _on_begin(conn):
            if conn.get_execution_options().get("cgpu_readonly"):
                conn.exec_driver_sql("BEGIN")
                return
            if not write_lock.acquire(timeout=30):
                raise TimeoutError("the database is busy, try again")
            conn.info["cgpu_wlock"] = True
            try:
                conn.exec_driver_sql("BEGIN IMMEDIATE")  # still guards against other processes
            except BaseException:
                conn.info.pop("cgpu_wlock", None)
                write_lock.release()
                raise

        def _release(conn):
            if conn.info.pop("cgpu_wlock", False):
                write_lock.release()

        event.listen(engine, "commit", _release)
        event.listen(engine, "rollback", _release)
        return engine
    return create_engine(url, pool_pre_ping=True)
