"""PostgreSQL 方言、自动建库建表 SQL、PGRow 行兼容与 pgvector SQL 预过滤结构离线测试。

诚实说明：本机未安装 Docker 或 PostgreSQL 服务端，因此这里对 PG 连接执行器、SQL 生成、库名安全校验、
自动建表 DDL 与 pgvector 查询结构做精确离线断言；真实 PG 服务端实跑需 Docker 或本机安装 PG 后执行（见 SOP）。
"""
from aftercare.infra.db import (
    PGConnWrapper,
    PGRow,
    _to_pg_ddl_list,
    is_postgres_target,
)
from aftercare.retrieval.store import VectorStore
from aftercare.schemas.security import AccessContext
from aftercare.security.policy import build_sql_where


def test_pg_ddl_has_all_tables_and_no_sqlite_autoincrement():
    stmts = _to_pg_ddl_list()
    joined = "\n".join(stmts).upper()
    assert "AUTOINCREMENT" not in joined and "PRAGMA" not in joined
    assert "BIGSERIAL PRIMARY KEY" in joined
    for tbl in ("users", "chunks", "doc_hashes", "quarantine_log", "orders", "products", "tickets", "threads_meta", "memories", "request_logs"):
        assert f"create table if not exists {tbl}" in "\n".join(stmts).lower()


def test_pg_acl_sql_uses_jsonb_and_keeps_status_filter():
    access = AccessContext(user_id="u1", username="a", role="agent_staff", dept="service", clearance=1)
    where, params = build_sql_where(access, site="US", as_of_date="2026-12-24", dialect="postgres")
    assert "jsonb_array_length" in where and "jsonb_array_elements_text" in where
    assert "json_each(" not in where
    assert "status = 'active'" in where and "classification <= ?" in where and "effective_date <= ?" in where
    assert params[:4] == ["local", 1, "agent_staff", "service"]


def test_pg_row_and_conn_wrapper_compatibility():
    r = PGRow({"cnt": 5, "name": "abc"})
    assert r[0] == 5 and r["name"] == "abc" and list(r.keys()) == ["cnt", "name"]

    recorded = {}

    class FakeCur:
        def __init__(self):
            self.rowcount = 1

        def execute(self, sql, params):
            recorded["sql"] = sql
            recorded["params"] = params

        def fetchone(self):
            return {"ok": 1}

        def fetchall(self):
            return [{"ok": 1}]

    class FakeConn:
        def cursor(self):
            return FakeCur()

    w = PGConnWrapper(FakeConn())
    out = w.execute("SELECT * FROM orders WHERE order_id = ? LIMIT ?", ("O-US-001", 5))
    assert recorded["sql"] == "SELECT * FROM orders WHERE order_id = %s LIMIT %s"
    assert recorded["params"] == ("O-US-001", 5)
    assert out.fetchone()[0] == 1  # PGRow 支持下标
    assert w.execute("PRAGMA foreign_keys=ON;") is None  # PRAGMA 在 PG 下忽略


def test_postgres_target_detection_and_dbname_injection_guard(monkeypatch):
    assert is_postgres_target("postgresql://u:p@localhost:5432/db1") is True
    assert is_postgres_target("C:/tmp/test.db") is False

    from aftercare.infra import db as db_mod
    with __import__("pytest").raises(ValueError):
        db_mod._ensure_postgres_database_exists('postgresql://u:p@127.0.0.1:5432/bad"; DROP DATABASE x;--')


def test_pgvector_sql_enforces_prefilter_before_order_and_limit(monkeypatch):
    """验证 pgvector 查询 SQL 中 ACL/状态/站点/生效日期全部出现在 WHERE 段（ORDER BY ... LIMIT 之前）。"""
    captured = {}

    class FakeCur:
        def fetchall(self):
            return []

    class FakeConnCtx:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    from aftercare.retrieval import store as store_mod

    def fake_get_conn(db_path=None):
        class C:
            def execute(self, sql, params=()):
                captured["sql"] = sql
                captured["params"] = params
                return FakeCur()
        return FakeConnCtxWith(C())


    class FakeConnCtxWith:
        def __init__(self, conn):
            self.conn = conn

        def __enter__(self):
            return self.conn

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(store_mod, "get_conn", fake_get_conn)
    st = VectorStore("postgresql://postgres:postgres@127.0.0.1:5432/aftercare", backend="pgvector")
    access = AccessContext(user_id="u1", username="a", role="agent_staff", dept="service", clearance=1)
    st._dense_search_pgvector([0.1] * 512, access, 5, "US", "2026-12-24", ["policy"], True)

    sql = captured["sql"]
    where_part = sql.split("ORDER BY")[0]
    assert "WHERE" in where_part
    assert "tenant_id = ?" in where_part and "classification <= ?" in where_part and "status = 'active'" in where_part
    assert "jsonb_array_elements_text" in where_part
    assert "effective_date <= ?" in where_part and "(site = ? OR site = 'ALL')" in where_part
    assert "doc_type IN" in where_part
    assert "<=> CAST(? AS vector)" in sql
