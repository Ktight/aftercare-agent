"""交接文档明确后端缺陷的最小离线回归测试，不连接真实 PG、Docker 或模型。"""
import sqlite3
from contextlib import contextmanager
from threading import Lock
from unittest.mock import Mock, patch

import pytest
from langchain_core.exceptions import OutputParserException
from langgraph.checkpoint.memory import InMemorySaver

from aftercare.api.deps import AppContainer
from aftercare.graph.builder import build_graph, close_graph
from aftercare.graph.model_adapter import LangChainLiveAdapter
from aftercare.infra import db as db_mod
from aftercare.infra.settings import PROJECT_ROOT, settings_without_env_cache


def test_build_graph_routes_postgres_dsn_and_closes_connection():
    saver, conn = InMemorySaver(), Mock()
    with patch("aftercare.graph.builder.build_checkpointer", return_value=(saver, conn)) as build_cp:
        graph = build_graph(checkpoint_db_path=None, postgres_dsn="postgresql://u:p@127.0.0.1/db")
    build_cp.assert_called_once_with(None, postgres_dsn="postgresql://u:p@127.0.0.1/db")
    assert graph._aftercare_checkpoint_conn is conn
    close_graph(graph)
    conn.close.assert_called_once()


def test_build_graph_closes_owned_connection_when_compile_fails():
    conn = Mock()
    with patch("aftercare.graph.builder.build_checkpointer", return_value=(Mock(), conn)), patch(
        "aftercare.graph.builder.StateGraph.compile", side_effect=RuntimeError("compile failed")
    ):
        with pytest.raises(RuntimeError, match="compile failed"):
            build_graph(checkpoint_db_path="unused.db")
    conn.close.assert_called_once()


def test_app_container_pg_initialization_and_shutdown():
    settings = settings_without_env_cache(
        app_mode="mock", app_env="test", db_backend="postgres",
        database_url="postgresql://u:p@127.0.0.1/db", embedding_provider="mock_hash",
        vector_store_backend="sqlite", auth_secret_key="test-secret",
    )
    graph = Mock()
    with patch("aftercare.api.deps.init_tables"), patch("aftercare.api.deps.seed_runtime_data"), patch(
        "aftercare.api.deps.ingest_corpus"
    ), patch("aftercare.api.deps.RetrievalService"), patch("aftercare.api.deps.build_graph", return_value=graph) as build, patch("aftercare.api.deps.close_graph") as close:
        container = AppContainer(settings=settings)
        assert build.call_args.kwargs["postgres_dsn"] == settings.database_url
        assert build.call_args.kwargs["checkpoint_db_path"] is None
        container.close()
        close.assert_called_once_with(graph)


def test_pg_extension_failure_rolls_back_to_savepoint_before_ddl():
    settings = settings_without_env_cache(
        db_backend="postgres", vector_store_backend="chroma", auth_secret_key="test-secret"
    )
    calls = []
    aborted = False

    class FakeCursor:
        def fetchall(self):
            return []

    class FakeConn:
        def execute(self, sql, params=()):
            nonlocal aborted
            calls.append(sql)
            if sql == "SELECT version FROM schema_migrations":
                return FakeCursor()
            if sql == "SAVEPOINT before_vector_extension":
                aborted = False
            elif sql == "CREATE EXTENSION IF NOT EXISTS vector":
                aborted = True
                raise RuntimeError("extension unavailable")
            elif sql == "ROLLBACK TO SAVEPOINT before_vector_extension":
                aborted = False
            elif aborted:
                raise RuntimeError("current transaction is aborted")

    @contextmanager
    def fake_get_conn(*args, **kwargs):
        yield FakeConn()

    with patch.object(db_mod, "_ensure_postgres_database_exists"), patch.object(db_mod, "get_conn", fake_get_conn):
        db_mod.init_tables(settings.database_url, settings=settings)
    assert "ROLLBACK TO SAVEPOINT before_vector_extension" in calls
    assert any(sql.startswith("CREATE TABLE IF NOT EXISTS users") for sql in calls)
    assert "SELECT pg_advisory_xact_lock(?)" in calls


def test_pg_extension_failure_is_fatal_when_pgvector_required():
    settings = settings_without_env_cache(
        db_backend="postgres", vector_store_backend="pgvector", auth_secret_key="test-secret"
    )

    class FakeConn:
        def execute(self, sql, params=()):
            raise RuntimeError("extension unavailable")

    @contextmanager
    def fake_get_conn(*args, **kwargs):
        yield FakeConn()

    with patch.object(db_mod, "_ensure_postgres_database_exists"), patch.object(db_mod, "get_conn", fake_get_conn):
        with pytest.raises(RuntimeError, match="extension unavailable"):
            db_mod.init_tables(settings.database_url, settings=settings)


def _live_adapter():
    adapter = LangChainLiveAdapter.__new__(LangChainLiveAdapter)
    adapter._method = "function_calling"
    adapter.call_count = 0
    adapter.call_budget = 5
    adapter._budget_lock = Lock()
    adapter.token_usage = 0
    adapter.last_response_model = None
    adapter.usage_stats = {
        "input_tokens": 0, "output_tokens": 0, "total_tokens": 0,
        "cache_read_tokens": 0, "cache_miss_tokens": 0,
    }
    return adapter


def test_structured_auth_error_does_not_retry_or_double_charge():
    adapter = _live_adapter()
    runnable = Mock()
    runnable.invoke.side_effect = RuntimeError("401 unauthorized")
    adapter._llm = Mock()
    adapter._llm.with_structured_output.return_value = runnable
    with pytest.raises(RuntimeError, match="401"):
        adapter._structured(dict, [])
    assert adapter.call_count == 1
    adapter._llm.with_structured_output.assert_called_once()


def test_structured_parser_error_retries_once_with_separate_budget():
    adapter = _live_adapter()
    first, second = Mock(), Mock()
    first.invoke.side_effect = OutputParserException("invalid schema")
    second.invoke.return_value = {"raw": None, "parsed": {"ok": True}, "parsing_error": None}
    adapter._llm = Mock()
    adapter._llm.with_structured_output.side_effect = [first, second]
    assert adapter._structured(dict, []) == {"ok": True}
    assert adapter.call_count == 2
    assert adapter._llm.with_structured_output.call_args_list[0].kwargs["method"] == "function_calling"
    assert adapter._llm.with_structured_output.call_args_list[1].kwargs["method"] == "json_mode"


def test_default_secret_rejected_outside_local_but_allowed_for_local_mock():
    kwargs = {"app_mode": "mock", "auth_secret_key": "local-dev-secret-change-me"}
    settings_without_env_cache(**kwargs).validate_auth_security()
    with pytest.raises(RuntimeError, match="AUTH_SECRET_KEY"):
        settings_without_env_cache(**kwargs, app_env="production").validate_auth_security()
    with pytest.raises(RuntimeError, match="AUTH_SECRET_KEY"):
        settings_without_env_cache(**{**kwargs, "app_mode": "live"}).validate_auth_security()


@pytest.mark.asyncio
async def test_lifespan_closes_container_on_shutdown():
    from aftercare.api.main import lifespan

    container = Mock()
    app = Mock()
    with patch("aftercare.api.main.AppContainer", return_value=container):
        async with lifespan(app):
            assert app.state.container is container
    container.close.assert_called_once()


def test_dockerfile_copies_build_metadata_before_editable_install():
    text = (PROJECT_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert text.index("COPY pyproject.toml ./") < text.index("pip install --no-deps -e .")


def test_sse_stops_before_next_node_after_client_disconnect():
    from aftercare.api.routes import _run_graph_sse

    graph = Mock()
    graph.stream.return_value = iter([{"parse_request": {}}, {"generate": {}}])
    checks = iter([False, True])
    events = list(_run_graph_sse(graph, {}, {"run_id": "run-1"}, "th-1", lambda: next(checks)))
    assert "event: step" in events[1]
    assert "generate" not in events[-1]
    assert "event: final" not in "".join(events)


def test_sqlite_init_tables_closes_connection(tmp_path):
    real_connect = sqlite3.connect
    opened = []

    def tracked_connect(*args, **kwargs):
        conn = real_connect(*args, **kwargs)
        opened.append(conn)
        return conn

    with patch.object(db_mod.sqlite3, "connect", tracked_connect):
        db_mod.init_tables(tmp_path / "closed.db")
    assert opened
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        opened[0].execute("SELECT 1")
