"""运行时依赖容器（组装模型适配器、检索服务与编译图）。"""
from threading import Lock

from fastapi import Request

from aftercare.graph.builder import build_graph, close_graph
from aftercare.graph.model_adapter import LangChainLiveAdapter, RuleMockAdapter
from aftercare.infra.db import close_postgres_pools, init_tables
from aftercare.infra.seed import seed_runtime_data
from aftercare.infra.settings import PROJECT_ROOT, Settings, get_settings
from aftercare.retrieval.embeddings import get_embedding_provider
from aftercare.retrieval.ingest import ingest_corpus
from aftercare.retrieval.rerank import LocalCrossEncoderReranker, NoopReranker
from aftercare.retrieval.service import RetrievalService
from aftercare.retrieval.store import VectorStore


class AppContainer:
    def __init__(self, settings: Settings | None = None, db_path: str | None = None, checkpoint_path: str | None = None):
        self.settings = settings or get_settings()
        self.settings.validate_auth_security()
        self._thread_locks: dict[str, Lock] = {}
        self._thread_locks_guard = Lock()
        self.is_pg = self.settings.db_backend.lower() == "postgres" or str(db_path or "").startswith(("postgres://", "postgresql://"))
        if self.is_pg:
            self.db_path = str(db_path or self.settings.database_url)
        else:
            self.db_path = str(db_path) if db_path else str(self.settings.abs_path(self.settings.sqlite_db_path))
        self.checkpoint_path = checkpoint_path or str(self.settings.abs_path(self.settings.checkpoint_db_path))

        # 1. 初始化业务库（自动建库建表）与幂等种子数据
        init_tables(self.db_path, settings=self.settings)
        seed_runtime_data(self.db_path)

        # 2. 初始化检索组件与知识库（哈希 + 后端向量存在性双重判断幂等入库）
        embedder = get_embedding_provider(self.settings)
        self.store = VectorStore(self.db_path, backend=self.settings.vector_store_backend)
        reranker = LocalCrossEncoderReranker(self.settings.local_rerank_model) if self.settings.rerank_provider == "cross_encoder" else NoopReranker()
        self.retrieval_service = RetrievalService(self.store, embedder, reranker)

        corpus_dir = PROJECT_ROOT / "data" / "corpus"
        if corpus_dir.exists():
            self.last_ingest_stats = ingest_corpus(self.store, corpus_dir, embedder, db_path=self.db_path)
        else:
            self.last_ingest_stats = None

        # 3. 模型适配器（Mock 或 Live）
        if self.settings.app_mode.lower() == "live":
            self.model_adapter = LangChainLiveAdapter(self.settings)
            self.is_degraded_mode = False
        else:
            self.model_adapter = RuleMockAdapter()
            self.is_degraded_mode = True

        # 4. 编译图（挂持久化 Checkpointer：SQLite 或 PostgreSQL）
        self.graph = build_graph(
            checkpoint_db_path=None if self.is_pg else self.checkpoint_path,
            postgres_dsn=self.settings.database_url if self.is_pg else None,
        )

    def thread_lock(self, thread_id: str) -> Lock:
        """同一会话的审批流串行执行，避免并发恢复同一个 Checkpointer 线程。"""
        with self._thread_locks_guard:
            return self._thread_locks.setdefault(thread_id, Lock())

    def close(self) -> None:
        try:
            close_graph(self.graph)
        finally:
            if self.is_pg:
                close_postgres_pools()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

    def runnable_config(self, thread_id: str, run_id: str) -> dict:
        return {
            "configurable": {
                "thread_id": thread_id,
                "retrieval_service": self.retrieval_service,
                "model_adapter": self.model_adapter,
                "db_path": self.db_path,
                "as_of_date": self.settings.as_of_date,
                "max_tool_calls": self.settings.max_tool_calls,
                "max_retrieval_retry": self.settings.max_retrieval_retry,
                "max_generation_retry": self.settings.max_generation_retry,
                "long_term_memory_enabled": self.settings.long_term_memory_enabled,
                "long_term_memory_limit": self.settings.long_term_memory_limit,
            },
            "run_id": run_id,
        }


def get_container(request: Request) -> AppContainer:
    return request.app.state.container
