"""真实 PostgreSQL 集成测试；仅显式设置 AFTERCARE_TEST_POSTGRES_DSN 时运行。"""
import os

import pytest

from aftercare.graph.builder import build_graph, close_graph
from aftercare.infra.db import close_postgres_pools, get_conn, init_tables
from aftercare.infra.seed import seed_runtime_data

DSN = os.environ.get("AFTERCARE_TEST_POSTGRES_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="未配置 AFTERCARE_TEST_POSTGRES_DSN，跳过真实 PostgreSQL 测试")


def test_postgres_schema_pool_seed_and_checkpointer():
    try:
        init_tables(DSN)
        init_tables(DSN)
        seed_runtime_data(DSN)
        with get_conn(DSN) as conn:
            assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 4
            assert conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 2
        graph = build_graph(postgres_dsn=DSN)
        try:
            assert graph is not None
        finally:
            close_graph(graph)
    finally:
        close_postgres_pools()
