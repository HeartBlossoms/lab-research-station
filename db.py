"""SQLite 数据库访问。"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import config


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def get_connection() -> sqlite3.Connection:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.DATABASE_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


@contextmanager
def db_session(immediate: bool = False) -> Iterator[sqlite3.Connection]:
    conn = get_connection()
    try:
        if immediate:
            conn.execute("BEGIN IMMEDIATE")
        else:
            conn.execute("BEGIN")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with db_session() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS members (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                sort_order INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS rounds (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                round_number INTEGER NOT NULL UNIQUE,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                published_at TEXT
            );

            CREATE TABLE IF NOT EXISTS shifts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                round_id INTEGER NOT NULL REFERENCES rounds(id) ON DELETE CASCADE,
                shift_number INTEGER NOT NULL,
                member1_id INTEGER NOT NULL REFERENCES members(id),
                member2_id INTEGER NOT NULL REFERENCES members(id),
                status TEXT NOT NULL DEFAULT 'pending',
                completed_at TEXT,
                completed_by INTEGER REFERENCES members(id),
                UNIQUE(round_id, shift_number),
                CHECK(member1_id <> member2_id)
            );

            CREATE TABLE IF NOT EXISTS preferences (
                member_id INTEGER PRIMARY KEY REFERENCES members(id) ON DELETE CASCADE,
                prefer_any INTEGER NOT NULL DEFAULT 1,
                partner1_id INTEGER REFERENCES members(id),
                partner2_id INTEGER REFERENCES members(id),
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS swap_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                round_id INTEGER NOT NULL REFERENCES rounds(id) ON DELETE CASCADE,
                shift_a_number INTEGER NOT NULL,
                shift_b_number INTEGER NOT NULL,
                before_a TEXT NOT NULL,
                before_b TEXT NOT NULL,
                after_a TEXT NOT NULL,
                after_b TEXT NOT NULL,
                participants TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS magnet_shifts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                shift_number INTEGER NOT NULL UNIQUE,
                member1_id INTEGER NOT NULL REFERENCES members(id),
                member2_id INTEGER NOT NULL REFERENCES members(id),
                status TEXT NOT NULL DEFAULT 'pending',
                completed_at TEXT,
                CHECK(member1_id <> member2_id)
            );

            CREATE TABLE IF NOT EXISTS magnet_swap_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                shift_a_number INTEGER NOT NULL,
                shift_b_number INTEGER NOT NULL,
                before_a TEXT NOT NULL,
                before_b TEXT NOT NULL,
                after_a TEXT NOT NULL,
                after_b TEXT NOT NULL,
                participants TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )

        count = conn.execute("SELECT COUNT(*) AS c FROM members").fetchone()["c"]
        if count == 0:
            seed_members(conn)


def seed_members(conn: sqlite3.Connection) -> None:
    inactive = getattr(config, "INACTIVE_MEMBERS", set())
    for idx, item in enumerate(config.MEMBERS):
        active = 0 if item["name"] in inactive else 1
        conn.execute(
            """
            INSERT INTO members (code, name, active, sort_order)
            VALUES (?, ?, ?, ?)
            """,
            (item["code"], item["name"], active, idx),
        )
    for row in conn.execute("SELECT id FROM members").fetchall():
        conn.execute(
            """
            INSERT OR IGNORE INTO preferences
                (member_id, prefer_any, partner1_id, partner2_id, updated_at)
            VALUES (?, 1, NULL, NULL, ?)
            """,
            (row["id"], utc_now()),
        )


def reset_database() -> None:
    """删除库文件并重建（用于按最新名单重新初始化）。"""
    path = config.DATABASE_PATH
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(path) + suffix) if suffix else path
        if p.exists():
            p.unlink()
    init_db()


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return dict(row)


def schema_is_current(conn: sqlite3.Connection) -> bool:
    cols = {row[1] for row in conn.execute("PRAGMA table_info(members)").fetchall()}
    # 旧版含 username/password_hash；新版只有姓名字段
    if "username" in cols or "password_hash" in cols:
        return False
    if "name" not in cols or "code" not in cols:
        return False
    return True


def ensure_db() -> Path:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    if config.DATABASE_PATH.exists():
        conn = get_connection()
        try:
            if not schema_is_current(conn):
                conn.close()
                reset_database()
                return config.DATABASE_PATH
        finally:
            try:
                conn.close()
            except Exception:
                pass
    init_db()
    return config.DATABASE_PATH
