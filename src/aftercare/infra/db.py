"""SQLite 数据访问层（本地零 Docker 可运行；提供事务原子性与唯一约束幂等）。"""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from aftercare.infra.settings import Settings, get_settings

DDL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL,
    dept TEXT NOT NULL,
    clearance INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS chunks (
    chunk_id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL,
    text TEXT NOT NULL,
    site TEXT NOT NULL,
    doc_type TEXT NOT NULL,
    section_path TEXT NOT NULL,
    version TEXT NOT NULL,
    effective_date TEXT NOT NULL,
    source_name TEXT NOT NULL,
    source_url TEXT NOT NULL,
    tenant_id TEXT NOT NULL DEFAULT 'local',
    classification INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active',
    allowed_roles TEXT NOT NULL DEFAULT '[]',
    allowed_depts TEXT NOT NULL DEFAULT '[]',
    embedding TEXT,
    combined_hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(doc_id);
CREATE INDEX IF NOT EXISTS idx_chunks_filter ON chunks(tenant_id, classification, site, effective_date);

CREATE TABLE IF NOT EXISTS doc_hashes (
    doc_id TEXT PRIMARY KEY,
    combined_hash TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS quarantine_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id TEXT NOT NULL,
    reasons_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY,
    site TEXT NOT NULL,
    status TEXT NOT NULL,
    order_date TEXT NOT NULL,
    delivered_date TEXT,
    items_json TEXT NOT NULL,
    paid_amount TEXT NOT NULL,
    currency TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS products (
    sku TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    ingredients_json TEXT NOT NULL,
    label_claims TEXT NOT NULL,
    net_weight TEXT NOT NULL,
    category TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tickets (
    ticket_id TEXT PRIMARY KEY,
    idempotency_key TEXT UNIQUE NOT NULL,
    thread_id TEXT NOT NULL,
    initiator_user_id TEXT NOT NULL,
    order_id TEXT NOT NULL,
    site TEXT NOT NULL,
    action_type TEXT NOT NULL,
    amount TEXT NOT NULL,
    currency TEXT NOT NULL,
    status TEXT NOT NULL,
    reviewer_id TEXT,
    review_comment TEXT DEFAULT '',
    draft_text TEXT DEFAULT '',
    approved_text TEXT DEFAULT '',
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tickets_thread ON tickets(thread_id);

CREATE TABLE IF NOT EXISTS threads_meta (
    thread_id TEXT PRIMARY KEY,
    owner_user_id TEXT NOT NULL,
    initiator_user_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL DEFAULT 'local',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS request_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    user_query TEXT NOT NULL,
    intent TEXT DEFAULT '',
    playbook_type TEXT DEFAULT '',
    degraded INTEGER NOT NULL DEFAULT 0,
    final_json TEXT NOT NULL,
    trace_json TEXT NOT NULL,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    rule_version TEXT NOT NULL DEFAULT 'v1.0',
    created_at TEXT NOT NULL
);
"""


def db_file_path(settings: Settings | None = None, override: str | Path | None = None) -> Path:
    if override is not None:
        p = Path(override)
        if not p.is_absolute():
            p = (get_settings().abs_path("") / p).resolve()
        p.parent.mkdir(parents=True, exist_ok=True)
        return p
    settings = settings or get_settings()
    return settings.abs_path(settings.sqlite_db_path)


@contextmanager
def get_conn(db_path: str | Path | None = None) -> Iterator[sqlite3.Connection]:
    """打开连接并在退出时自动提交或回滚，保证事务原子性。"""
    path = db_file_path(override=db_path) if db_path is not None else db_file_path()
    conn = sqlite3.connect(str(path), timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON;")
    try:
        conn.execute("BEGIN")
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def init_tables(db_path: str | Path | None = None) -> None:
    path = db_file_path(override=db_path) if db_path is not None else db_file_path()
    with sqlite3.connect(str(path)) as conn:
        conn.executescript(DDL)
        conn.commit()


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {k: row[k] for k in row.keys()}


def rows_to_dicts(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    return [{k: r[k] for k in r.keys()} for r in rows]


def parse_json_list(raw: str | None) -> list:
    if not raw:
        return []
    try:
        v = json.loads(raw)
        return v if isinstance(v, list) else []
    except json.JSONDecodeError:
        return []
