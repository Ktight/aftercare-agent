"""运行时依赖容器（组装模型适配器、检索服务与编译图）。"""
from fastapi import Request

from aftercare.graph.builder import build_graph
from aftercare.graph.model_adapter import LangChainLiveAdapter, RuleMockAdapter
from aftercare.infra.db import init_tables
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
        self.db_path = db_path or str(self.settings.abs_path(self.settings.sqlite_db_path))
        self.checkpoint_path = checkpoint_path or str(self.settings.abs_path(self.settings.checkpoint_db_path))

        # 1. 初始化业务库与种子数据
        init_tables(self.db_path)
        seed_runtime_data(self.db_path)

        # 2. 初始化检索组件与知识库
        embedder = get_embedding_provider(self.settings)
        self.store = VectorStore(self.db_path)
        reranker = LocalCrossEncoderReranker(self.settings.local_rerank_model) if self.settings.rerank_provider == "cross_encoder" else NoopReranker()
        self.retrieval_service = RetrievalService(self.store, embedder, reranker)

        corpus_dir = PROJECT_ROOT / "data" / "corpus"
        if corpus_dir.exists():
            # 幂等导入：正文/权限/向量模型未变的文档由 combined_hash 秒级跳过；变更或切换模型时自动重算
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

        # 4. 编译图（挂持久化 Checkpointer）
        self.graph = build_graph(checkpoint_db_path=self.checkpoint_path)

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
            },
            "run_id": run_id,
        }


def get_container(request: Request) -> AppContainer:
    return request.app.state.container
