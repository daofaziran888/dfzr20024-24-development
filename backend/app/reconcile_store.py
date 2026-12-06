"""工时核销底单的持久化层。

经费项目本身仍登记在 ``modules`` 表的 ``grant`` 记录里（既有 20 个业务模块
数量不变）；工时工序完成记录、核销底单、原收据受理记录与核销回执使用同一个
sqlite 文件中的独立表，保证核销提交的幂等与扣款一致性。
"""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Iterator

# 与 app.store.Store 使用同一个数据库文件，便于备份与事务排查。
DEFAULT_DB_PATH = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS wr_process (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    book_no TEXT NOT NULL,
    book_title TEXT DEFAULT '',
    restore_id INTEGER,
    name TEXT NOT NULL,
    stage TEXT DEFAULT '',
    actual_hours REAL NOT NULL DEFAULT 0,
    hour_rate REAL NOT NULL DEFAULT 0,
    amount REAL NOT NULL DEFAULT 0,
    handler TEXT DEFAULT '',
    completed_at TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT '已确认',
    completed INTEGER NOT NULL DEFAULT 1,
    withdraw_reason TEXT DEFAULT '',
    withdrawn_at TEXT DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS wr_sheet (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sheet_no TEXT NOT NULL UNIQUE,
    grant_id INTEGER,
    grant_name TEXT DEFAULT '',
    project_code TEXT DEFAULT '',
    scope_text TEXT DEFAULT '',
    scope_books TEXT DEFAULT '[]',
    status TEXT NOT NULL DEFAULT '已导出',
    total_amount REAL NOT NULL DEFAULT 0,
    exported_by TEXT DEFAULT '财务',
    remark TEXT DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS wr_sheet_line (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sheet_id INTEGER NOT NULL,
    line_no INTEGER NOT NULL,
    process_code TEXT NOT NULL,
    book_no TEXT DEFAULT '',
    book_title TEXT DEFAULT '',
    process_name TEXT DEFAULT '',
    planned_amount REAL NOT NULL DEFAULT 0,
    actual_hours REAL NOT NULL DEFAULT 0,
    receipt_no TEXT DEFAULT '',
    actual_amount REAL,
    reason TEXT DEFAULT '',
    remaining_after REAL,
    line_status TEXT NOT NULL DEFAULT '待回填',
    writeoff_id INTEGER,
    updated_at TEXT DEFAULT '',
    UNIQUE(sheet_id, line_no)
);

CREATE TABLE IF NOT EXISTS wr_receipt (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    receipt_no TEXT NOT NULL,
    grant_id INTEGER NOT NULL,
    grant_name TEXT DEFAULT '',
    project_code TEXT DEFAULT '',
    process_code TEXT NOT NULL,
    amount REAL NOT NULL DEFAULT 0,
    handler TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT '已受理',
    accepted_at TEXT NOT NULL DEFAULT '',
    confirmed_at TEXT DEFAULT '',
    sheet_id INTEGER,
    line_id INTEGER,
    basis TEXT DEFAULT '',
    idem_key TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS wr_writeoff (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    voucher_no TEXT NOT NULL UNIQUE,
    idem_key TEXT NOT NULL UNIQUE,
    receipt_no TEXT NOT NULL,
    grant_id INTEGER NOT NULL,
    grant_name TEXT DEFAULT '',
    project_code TEXT DEFAULT '',
    process_code TEXT NOT NULL,
    process_name TEXT DEFAULT '',
    book_no TEXT DEFAULT '',
    amount REAL NOT NULL DEFAULT 0,
    handler TEXT DEFAULT '',
    sheet_id INTEGER,
    line_id INTEGER,
    basis TEXT DEFAULT '',
    project_remaining REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_wr_process_book ON wr_process(book_no);
CREATE INDEX IF NOT EXISTS idx_wr_line_sheet ON wr_sheet_line(sheet_id);
CREATE INDEX IF NOT EXISTS idx_wr_receipt_grant ON wr_receipt(grant_id);
CREATE INDEX IF NOT EXISTS idx_wr_writeoff_grant ON wr_writeoff(grant_id);
CREATE INDEX IF NOT EXISTS idx_wr_writeoff_process ON wr_writeoff(process_code);
"""


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def loads(value: Any, default: Any = None) -> Any:
    if value is None or value == "":
        return default
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default


class ReconcileStore:
    """工时核销表的轻量仓库；所有写业务在服务层组织，这里只提供事务与行读取。"""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else DEFAULT_DB_PATH
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db:
            db.executescript(SCHEMA)
            db.commit()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.commit()
            except Exception:
                db.rollback()
                raise

    @staticmethod
    def one(db: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        row = db.execute(sql, params).fetchone()
        return dict(row) if row is not None else None

    @staticmethod
    def all(db: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        return [dict(row) for row in db.execute(sql, params).fetchall()]


reconcile_store = ReconcileStore()
