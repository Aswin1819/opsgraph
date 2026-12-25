"""Database helpers. Plain psycopg 3, no ORM: the SQL is the point of this project."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

from .config import get_settings

SCHEMA_FILE = Path(__file__).with_name("schema.sql")


CONNECT_TIMEOUT_S = 10


@contextmanager
def connect(url: str | None = None) -> Iterator[psycopg.Connection]:
    """Owner connection (read/write). Commits on success, rolls back on error."""
    conn = psycopg.connect(url or get_settings().database_url, row_factory=dict_row, connect_timeout=CONNECT_TIMEOUT_S)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def connect_reader(url: str | None = None, statement_timeout_ms: int | None = None) -> Iterator[psycopg.Connection]:
    """Read-only connection for NL-to-SQL. Belt and braces: the role is already
    read-only, and we also open the session read-only with a statement timeout."""
    s = get_settings()
    timeout_ms = int(statement_timeout_ms if statement_timeout_ms is not None else s.nlsql_statement_timeout_ms)
    conn = psycopg.connect(
        url or s.reader_database_url, row_factory=dict_row, autocommit=False, connect_timeout=CONNECT_TIMEOUT_S
    )
    try:
        conn.read_only = True
        conn.execute(f"SET statement_timeout = {timeout_ms}")
        yield conn
    finally:
        try:
            conn.rollback()
        finally:
            conn.close()


def init_db(url: str | None = None, reader_url: str | None = None) -> None:
    """Create schemas, tables, views and the reader role (idempotent), then set the reader's
    password from READER_DATABASE_URL so it is never a hard-coded constant."""
    reader_password = conninfo_to_dict(reader_url or get_settings().reader_database_url).get("password")
    with connect(url) as conn:
        conn.execute(SCHEMA_FILE.read_text(encoding="utf-8"))
        if reader_password:
            conn.execute(sql.SQL("ALTER ROLE opsgraph_reader PASSWORD {}").format(sql.Literal(str(reader_password))))


def reset_db(url: str | None = None) -> None:
    """Drop all OpsGraph data. Used by tests and `opsgraph reset`."""
    with connect(url) as conn:
        conn.execute("DROP SCHEMA IF EXISTS analytics, core, raw, ops CASCADE")
    init_db(url)
