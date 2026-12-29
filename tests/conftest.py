"""pytest 全局夹具：所有单元/集成测试默认零 key、零外网、使用临时 SQLite 数据库与哈希测试向量桩。"""
import os
import tempfile
from pathlib import Path

# 必须在 import aftercare 模块前设置环境变量，确保 get_settings() 缓存拿到测试配置
_TEST_TMP = tempfile.mkdtemp(prefix="aftercare_pytest_")
os.environ["APP_MODE"] = "mock"
os.environ["EMBEDDING_PROVIDER"] = "mock_hash"
os.environ["VECTOR_STORE_BACKEND"] = "sqlite"
os.environ["DB_BACKEND"] = "sqlite"
os.environ["AUTH_SECRET_KEY"] = "pytest-secret-key-32-bytes-minimum-length!"
os.environ["SQLITE_DB_PATH"] = str(Path(_TEST_TMP) / "default_test.db")
os.environ["CHECKPOINT_DB_PATH"] = str(Path(_TEST_TMP) / "default_cp.db")

import pytest

from aftercare.api.deps import AppContainer
from aftercare.graph.builder import build_graph, close_graph
from aftercare.graph.model_adapter import RuleMockAdapter
from aftercare.infra.db import init_tables
from aftercare.infra.seed import seed_runtime_data
from aftercare.infra.settings import PROJECT_ROOT
from aftercare.retrieval.embeddings import HashEmbeddingProvider
from aftercare.retrieval.ingest import ingest_corpus
from aftercare.retrieval.service import RetrievalService
from aftercare.retrieval.store import VectorStore
from aftercare.schemas.security import AccessContext

CORPUS_DIR = PROJECT_ROOT / "data" / "corpus"


@pytest.fixture(autouse=True)
def close_runtime_resources(monkeypatch):
    """测试结束时释放容器与图连接，避免 SQLite ResourceWarning 被 GC 延迟暴露。"""
    containers = []
    original_init = AppContainer.__init__

    def tracked_init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        containers.append(self)

    monkeypatch.setattr(AppContainer, "__init__", tracked_init)
    yield
    for container in containers:
        container.close()


@pytest.fixture()
def db_path(tmp_path) -> str:
    p = tmp_path / "test_aftercare.db"
    init_tables(p)
    seed_runtime_data(p)
    return str(p)


@pytest.fixture()
def store_and_rs(db_path):
    embedder = HashEmbeddingProvider(256)
    store = VectorStore(db_path)
    ingest_corpus(store, CORPUS_DIR, embedder, db_path=db_path)
    rs = RetrievalService(store, embedder)
    return store, rs


@pytest.fixture()
def access_factory():
    def _make(role: str = "agent_staff", dept: str = "service", clearance: int = 1, user_id: str = "u-alice", username: str = "alice"):
        return AccessContext(user_id=user_id, username=username, role=role, dept=dept, clearance=clearance)

    return _make


@pytest.fixture()
def graph_factory(db_path, tmp_path):
    built = []

    def _build(model_adapter=None, retrieval_service=None, checkpoint_name="cp.db", **extra_cfg):
        if retrieval_service is None:
            embedder = HashEmbeddingProvider(256)
            st = VectorStore(db_path)
            ingest_corpus(st, CORPUS_DIR, embedder, db_path=db_path)
            retrieval_service = RetrievalService(st, embedder)
        graph = build_graph(checkpoint_db_path=tmp_path / checkpoint_name)
        adapter = model_adapter or RuleMockAdapter()
        built.append(graph)

        def _run_and_config(thread_id: str, run_id: str = "run-1", **overrides):
            cfg = {
                "thread_id": thread_id,
                "retrieval_service": retrieval_service,
                "model_adapter": adapter,
                "db_path": db_path,
                "as_of_date": "2026-12-24",
                "max_tool_calls": 4,
                "max_retrieval_retry": 2,
                "max_generation_retry": 1,
            }
            cfg.update(overrides)
            return {"configurable": cfg, "run_id": run_id}

        return graph, _run_and_config

    yield _build
    for graph in built:
        close_graph(graph)


@pytest.fixture()
def base_settings_kwargs():
    return {
        "app_mode": "mock",
        "embedding_provider": "mock_hash",
        "auth_secret_key": os.environ["AUTH_SECRET_KEY"],
        "as_of_date": "2026-12-24",
    }
