"""数据访问层：同时支持 SQLite（本地零配置默认）与 PostgreSQL（DB_BACKEND=postgres 或传入 postgres:// DSN）。

切换 PostgreSQL 无需手工写 SQL 建表：
- init_tables() 在 postgres 模式下自动连接实例维护库，若目标 database 不存在则自动 CREATE DATABASE；
- 自动执行 CREATE EXTENSION IF NOT EXISTS vector（用于 pgvector 后端）、全部 CREATE TABLE IF NOT EXISTS 与列迁移（ADD COLUMN IF NOT EXISTS）。
"""
import json
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any, Iterator
from urllib.parse import urlparse

from aftercare.infra.settings import Settings, get_settings

DDL = """
CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL,
    dept TEXT NOT NULL,
    clearance INTEGER NOT NULL,
    sso_provider TEXT NOT NULL DEFAULT '',
    sso_subject TEXT NOT NULL DEFAULT ''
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

CREATE TABLE IF NOT EXISTS memories (
    memory_id TEXT PRIMARY KEY,
    owner_user_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL DEFAULT 'local',
    category TEXT NOT NULL,
    content TEXT NOT NULL,
    source_thread_id TEXT NOT NULL DEFAULT '',
    source_order_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_memories_owner ON memories(owner_user_id, tenant_id);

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


def _to_pg_ddl_list() -> list[str]:
    """将通用建表 DDL 转成 PostgreSQL 方言（自增主键与索引）。每条独立执行兼容 psycopg3。"""
    stmts = [s.strip() for s in DDL.split(";") if s.strip()]
    pg_stmts = []
    for s in stmts:
        s_pg = s.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
        pg_stmts.append(s_pg)
    return pg_stmts


PG_EXTRA_MIGRATIONS = [
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS sso_provider TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS sso_subject TEXT NOT NULL DEFAULT ''",
]

SCHEMA_MIGRATIONS = {
    2: [
        "CREATE INDEX IF NOT EXISTS idx_threads_meta_tenant ON threads_meta(tenant_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_tickets_status ON tickets(status)",
        "CREATE INDEX IF NOT EXISTS idx_request_logs_thread ON request_logs(thread_id, created_at)",
    ],
}


def _migrate_schema(conn) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
    applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations").fetchall()}
    # 版本 1 为建表基线；旧库首次运行时登记，不重复执行 DDL。
    if 1 not in applied:
        conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)", (1, utc_now_iso()))
        applied.add(1)
    for version in sorted(SCHEMA_MIGRATIONS):
        if version in applied:
            continue
        for statement in SCHEMA_MIGRATIONS[version]:
            conn.execute(statement)
        conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)", (version, utc_now_iso()))


def is_postgres_target(db_path: str | Path | None = None) -> bool:
    s = str(db_path) if db_path is not None else ""
    if s.startswith(("postgresql://", "postgres://")):
        return True
    return db_path is None and get_settings().db_backend.lower() == "postgres"


def get_postgres_dsn(db_path: str | Path | None = None, settings: Settings | None = None) -> str:
    s = str(db_path) if db_path is not None else ""
    if s.startswith(("postgresql://", "postgres://")):
        return s
    return (settings or get_settings()).database_url


class PGRow(dict):
    """同时支持 row['col'] 与 row[0]（位置下标）及 row.keys() 的行对象，兼容现有所有取值写法。"""

    def __getitem__(self, key):
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)


class PGCursorWrapper:
    def __init__(self, cur):
        self._cur = cur

    def fetchone(self):
        row = self._cur.fetchone()
        return PGRow(row) if row is not None else None

    def fetchall(self) -> list[PGRow]:
        return [PGRow(r) for r in self._cur.fetchall()]

    @property
    def rowcount(self) -> int:
        return self._cur.rowcount


class PGConnWrapper:
    """把 psycopg3 连接包装成接近 sqlite3.Connection 的接口（自动把 ? 占位符替换为 %s）。"""

    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql: str, params=()):
        clean_sql = sql.strip()
        if clean_sql.upper().startswith("PRAGMA"):
            return None
        cur = self._conn.cursor()
        cur.execute(clean_sql.replace("?", "%s"), tuple(params) if params is not None else ())
        return PGCursorWrapper(cur)

    def executemany(self, sql: str, seq_of_params) -> None:
        cur = self._conn.cursor()
        cur.executemany(sql.strip().replace("?", "%s"), [tuple(p) for p in seq_of_params])

    def executescript(self, script: str) -> None:
        for stmt in script.split(";"):
            if stmt.strip():
                self._conn.execute(stmt.strip())


_PG_POOLS: dict[tuple[str, int, int], Any] = {}
_PG_POOLS_LOCK = Lock()


def _get_pg_pool(dsn: str, settings: Settings | None = None):
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    settings = settings or get_settings()
    key = (dsn, settings.pg_pool_min_size, settings.pg_pool_max_size)
    with _PG_POOLS_LOCK:
        pool = _PG_POOLS.get(key)
        if pool is None:
            pool = ConnectionPool(
                dsn,
                min_size=settings.pg_pool_min_size,
                max_size=settings.pg_pool_max_size,
                timeout=10,
                kwargs={"row_factory": dict_row},
                open=False,
            )
            _PG_POOLS[key] = pool
            pool.open()
        return pool


def close_postgres_pools() -> None:
    with _PG_POOLS_LOCK:
        pools = list(_PG_POOLS.values())
        _PG_POOLS.clear()
    for pool in pools:
        pool.close()


@contextmanager
def get_conn(db_path: str | Path | None = None, settings: Settings | None = None) -> Iterator[Any]:
    """打开连接并在退出时自动提交或回滚；根据目标自动选择 SQLite 或 PostgreSQL。"""
    if is_postgres_target(db_path):
        dsn = get_postgres_dsn(db_path, settings=settings)
        pool = _get_pg_pool(dsn, settings=settings)
        conn = pool.getconn()
        try:
            yield PGConnWrapper(conn)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            pool.putconn(conn)
        return

    path = db_file_path(override=db_path) if db_path is not None else db_file_path(settings)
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


_SAFE_DB_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")


def _ensure_postgres_database_exists(dsn: str) -> None:
    """连接同实例的维护库（优先 postgres，兜底 template1），若目标库不存在则自动创建。库名严格白名单防注入。"""
    import psycopg

    u = urlparse(dsn)
    dbname = (u.path or "/").lstrip("/") or "aftercare"
    if not _SAFE_DB_NAME.match(dbname):
        raise ValueError(f"PostgreSQL 数据库名不符合安全命名规则（仅字母数字下划线）：{dbname!r}")
    host = u.hostname or "127.0.0.1"
    port = u.port or 5432
    user = u.username or "postgres"
    password = u.password

    for maint_db in ("postgres", "template1"):
        maint_url = f"postgresql://{user}" + (f":{password}" if password is not None else "") + f"@{host}:{port}/{maint_db}"
        mconn = None
        try:
            mconn = psycopg.connect(maint_url, autocommit=True, connect_timeout=8)
            # 会话级咨询锁串行化同一实例的自动建库，避免两个应用实例同时 CREATE DATABASE
            mconn.execute("SELECT pg_advisory_lock(%s)", (1888279776,))
            row = mconn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (dbname,)).fetchone()
            if row is None:
                mconn.execute(f'CREATE DATABASE "{dbname}" ENCODING \'UTF8\'')
                print(f"[postgres] 已自动创建数据库: {dbname}", flush=True)
            mconn.execute("SELECT pg_advisory_unlock(%s)", (1888279776,))
            mconn.close()
            return
        except Exception as e:
            print(f"[postgres] 连接维护库 {maint_db} 创建数据库尝试失败：{type(e).__name__}: {e}", flush=True)
        finally:
            if mconn is not None and not mconn.closed:
                try:
                    mconn.execute("SELECT pg_advisory_unlock(%s)", (1888279776,))
                except Exception:
                    pass
                finally:
                    mconn.close()
    raise RuntimeError("无法连接 PostgreSQL 实例创建目标数据库，请确认数据库服务已启动且账号有 CREATEDB 权限")


def init_tables(db_path: str | Path | None = None, settings: Settings | None = None) -> None:
    if is_postgres_target(db_path):
        settings = settings or get_settings()
        dsn = get_postgres_dsn(db_path, settings=settings)
        _ensure_postgres_database_exists(dsn)
        with get_conn(dsn, settings=settings) as conn:
            # 同一数据库的建表与迁移串行执行；锁随连接事务结束自动释放
            conn.execute("SELECT pg_advisory_xact_lock(?)", (1888279777,))
            conn.execute("SAVEPOINT before_vector_extension")
            try:
                conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
            except Exception as e:
                if settings and settings.vector_store_backend == "pgvector":
                    raise
                # 扩展缺失允许降级为 Chroma，但必须先离开 PG 的中止事务
                conn.execute("ROLLBACK TO SAVEPOINT before_vector_extension")
                print(f"[postgres] pgvector 扩展创建跳过（若 VECTOR_STORE_BACKEND=pgvector 则必须安装 pgvector）：{e}", flush=True)
            for stmt in _to_pg_ddl_list():
                conn.execute(stmt)
            for m in PG_EXTRA_MIGRATIONS:
                conn.execute(m)
            _migrate_schema(conn)
        return

    path = db_file_path(settings=settings, override=db_path)
    # sqlite3.Connection 的上下文管理器只提交/回滚，不关闭连接
    with closing(sqlite3.connect(str(path))) as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.executescript(DDL)
        # 兼容历史数据库文件：为老库 users 表补齐 SSO 绑定列（幂等）
        cols = {r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
        for col_name in ("sso_provider", "sso_subject"):
            if col_name not in cols:
                conn.execute(f"ALTER TABLE users ADD COLUMN {col_name} TEXT NOT NULL DEFAULT ''")
        _migrate_schema(conn)
        conn.commit()


def db_file_path(settings: Settings | None = None, override: str | Path | None = None) -> Path:
    if override is not None:
        p = Path(override)
        if not p.is_absolute():
            p = (get_settings().abs_path("") / p).resolve()
        p.parent.mkdir(parents=True, exist_ok=True)
        return p
    settings = settings or get_settings()
    return settings.abs_path(settings.sqlite_db_path)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def row_to_dict(row) -> dict[str, Any] | None:
    if row is None:
        return None
    return {k: row[k] for k in row.keys()}


def rows_to_dicts(rows: list) -> list[dict[str, Any]]:
    return [{k: r[k] for k in r.keys()} for r in rows]


def parse_json_list(raw) -> list:
    if not raw:
        return []
    if isinstance(raw, list):
        return raw
    try:
        v = json.loads(raw)
        return v if isinstance(v, list) else []
    except (json.JSONDecodeError, TypeError):
        return []
