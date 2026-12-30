"""后端收尾：版本迁移、PG 连接池、限流和可配置部署边界。"""
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from aftercare.api.rate_limit import SlidingWindowRateLimiter
from aftercare.infra import db as db_mod
from aftercare.infra.db import _migrate_schema, get_conn, init_tables
from aftercare.infra.settings import settings_without_env_cache


def test_schema_migrations_are_versioned_and_idempotent(tmp_path):
    path = tmp_path / "migrated.db"
    init_tables(path)
    init_tables(path)
    with sqlite3.connect(path) as conn:
        versions = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
        indexes = {row[1] for row in conn.execute("PRAGMA index_list(tickets)")}
    assert versions == {1, 2}
    assert "idx_tickets_status" in indexes


def test_existing_database_is_upgraded_without_resetting_data():
    with sqlite3.connect(":memory:") as conn:
        conn.execute("CREATE TABLE users (user_id TEXT PRIMARY KEY)")
        conn.execute("INSERT INTO users VALUES ('u1')")
        conn.execute("CREATE TABLE threads_meta (tenant_id TEXT, created_at TEXT)")
        conn.execute("CREATE TABLE tickets (status TEXT)")
        conn.execute("CREATE TABLE request_logs (thread_id TEXT, created_at TEXT)")
        conn.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
        conn.execute("INSERT INTO schema_migrations VALUES (1, 'old')")
        _migrate_schema(conn)
        _migrate_schema(conn)
        assert conn.execute("SELECT user_id FROM users").fetchone()[0] == "u1"
        assert conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall() == [(1,), (2,)]


def test_pg_pool_connection_commits_and_is_returned():
    conn = Mock()
    pool = Mock()
    pool.getconn.return_value = conn
    with patch.object(db_mod, "_get_pg_pool", return_value=pool):
        with get_conn("postgresql://u:p@localhost/test", settings=settings_without_env_cache()) as wrapper:
            wrapper.execute("SELECT 1")
    conn.commit.assert_called_once()
    pool.putconn.assert_called_once_with(conn)


def test_pg_pool_connection_rolls_back_on_error():
    conn = Mock()
    pool = Mock()
    pool.getconn.return_value = conn
    with patch.object(db_mod, "_get_pg_pool", return_value=pool):
        with pytest.raises(RuntimeError, match="boom"):
            with get_conn("postgresql://u:p@localhost/test"):
                raise RuntimeError("boom")
    conn.rollback.assert_called_once()
    pool.putconn.assert_called_once_with(conn)


def test_close_postgres_pools_is_idempotent():
    pool = Mock()
    with patch.dict(db_mod._PG_POOLS, {("dsn", 1, 10): pool}, clear=True):
        db_mod.close_postgres_pools()
        db_mod.close_postgres_pools()
    pool.close.assert_called_once()


def test_ensure_postgres_database_uses_psycopg_placeholders():
    psycopg = pytest.importorskip("psycopg")

    class FakeMaintConn:
        closed = False

        def __init__(self):
            self.sqls = []

        def execute(self, sql, params=None):
            if params and "?" in sql:
                raise psycopg.ProgrammingError("the query has 0 placeholders but params were passed")
            self.sqls.append(sql)
            cur = Mock()
            cur.fetchone.return_value = None
            return cur

        def close(self):
            self.closed = True

    created = FakeMaintConn()
    with patch.object(psycopg, "connect", return_value=created):
        db_mod._ensure_postgres_database_exists("postgresql://postgres:postgres@127.0.0.1:5432/aftercare_test")
    assert 'CREATE DATABASE "aftercare_test"' in "\n".join(created.sqls)
    assert any("pg_advisory_unlock" in s for s in created.sqls)
    assert created.closed is True


def test_sliding_window_rate_limit_and_retry_after():
    limiter = SlidingWindowRateLimiter()
    assert limiter.check("client", "login", 2) == 0
    assert limiter.check("client", "login", 2) == 0
    assert 1 <= limiter.check("client", "login", 2) <= 60
    assert limiter.check("client", "chat", 2) == 0
    assert limiter.check("other", "login", 2) == 0


def test_rate_limit_dependency_can_be_disabled():
    from aftercare.api.rate_limit import rate_limit

    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(container=SimpleNamespace(settings=SimpleNamespace(rate_limit_enabled=False))))
    )
    rate_limit("login").dependency(request)


def test_cors_origins_and_static_toggle_settings():
    settings = settings_without_env_cache(
        cors_allow_origins="https://app.example, https://admin.example",
        serve_static_frontend=False,
    )
    assert settings.cors_origins() == ["https://app.example", "https://admin.example"]
    assert settings.serve_static_frontend is False
