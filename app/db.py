import sqlite3
import threading
from contextlib import contextmanager
from typing import Any, Iterator

import psycopg
from psycopg.rows import dict_row

from app.config import settings


def is_postgres() -> bool:
    return settings.database_url.startswith(("postgres://", "postgresql://"))


def _db_path() -> str:
    url = settings.database_url
    if url.startswith("sqlite:///"):
        return url.replace("sqlite:///", "", 1)
    return "tomato.db"


class DBWrapper:
    """Unified thin wrapper over SQLite and PostgreSQL (Neon) connections."""

    def __init__(self, conn: Any, pg: bool) -> None:
        self._conn = conn
        self._pg = pg

    def execute(self, sql: str, params: tuple | list = ()) -> Any:
        if self._pg:
            pg_sql = sql.replace("?", "%s").replace("MAX(0, active_orders - 1)", "GREATEST(0, active_orders - 1)")
            return self._conn.execute(pg_sql, params)
        return self._conn.execute(sql, params)

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()


_local = threading.local()


def get_connection() -> DBWrapper:
    wrapper = getattr(_local, "wrapper", None)
    if wrapper is None:
        if is_postgres():
            conn = psycopg.connect(settings.database_url, row_factory=dict_row, autocommit=False)
            wrapper = DBWrapper(conn, pg=True)
        else:
            conn = sqlite3.connect(_db_path(), check_same_thread=False, timeout=30.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            conn.execute("PRAGMA busy_timeout=5000;")
            wrapper = DBWrapper(conn, pg=False)
        _local.wrapper = wrapper
    return wrapper


@contextmanager
def transaction() -> Iterator[DBWrapper]:
    wrapper = get_connection()
    if not wrapper._pg:
        wrapper._conn.execute("BEGIN IMMEDIATE;")
    try:
        yield wrapper
        wrapper.commit()
    except Exception:
        wrapper.rollback()
        raise


def init_db() -> None:
    wrapper = get_connection()
    stmts = [
        """
        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            role TEXT NOT NULL CHECK(role IN ('customer', 'restaurant', 'rider', 'admin')),
            name TEXT NOT NULL,
            lat DOUBLE PRECISION,
            lng DOUBLE PRECISION,
            capacity INTEGER DEFAULT 2,
            active_orders INTEGER DEFAULT 0,
            created_at DOUBLE PRECISION NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS orders (
            id TEXT PRIMARY KEY,
            customer_id TEXT NOT NULL,
            restaurant_id TEXT NOT NULL,
            rider_id TEXT,
            status TEXT NOT NULL,
            total DOUBLE PRECISION NOT NULL,
            items_json TEXT NOT NULL,
            delivery_lat DOUBLE PRECISION NOT NULL,
            delivery_lng DOUBLE PRECISION NOT NULL,
            restaurant_lat DOUBLE PRECISION NOT NULL,
            restaurant_lng DOUBLE PRECISION NOT NULL,
            payment_status TEXT NOT NULL DEFAULT 'PENDING',
            delay_reason TEXT,
            created_at DOUBLE PRECISION NOT NULL,
            updated_at DOUBLE PRECISION NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS idempotency_keys (
            key TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            response_status INTEGER NOT NULL,
            response_body TEXT NOT NULL,
            created_at DOUBLE PRECISION NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS dispatch_offers (
            id TEXT PRIMARY KEY,
            order_id TEXT NOT NULL,
            rider_id TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('PENDING', 'ACCEPTED', 'REJECTED', 'EXPIRED', 'SUPERSEDED')),
            expires_at DOUBLE PRECISION NOT NULL,
            created_at DOUBLE PRECISION NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_offers_rider_status ON dispatch_offers(rider_id, status)",
        "CREATE INDEX IF NOT EXISTS idx_offers_order_status ON dispatch_offers(order_id, status)",
        """
        CREATE TABLE IF NOT EXISTS processed_webhooks (
            event_id TEXT PRIMARY KEY,
            order_id TEXT NOT NULL,
            processed_at DOUBLE PRECISION NOT NULL
        )
        """,
    ]
    for s in stmts:
        wrapper.execute(s)
    wrapper.commit()
