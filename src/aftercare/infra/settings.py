"""配置中心：统一从环境变量读取，不在代码里写死 API key。

默认所有模式均为无 key 可运行（Mock 模型 + 哈希测试向量桩 + SQLite 存储）。
切换到真实模型时，只需在终端设置环境变量（APP_MODE=live, LLM_*）或 EMBEDDING_PROVIDER。
"""
from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_mode: str = Field(default="mock", validation_alias="APP_MODE")
    app_env: str = Field(default="local", validation_alias="APP_ENV")
    serve_static_frontend: bool = Field(default=True, validation_alias="SERVE_STATIC_FRONTEND")
    cors_allow_origins: str = Field(
        default="http://localhost:5173,http://127.0.0.1:5173,http://localhost:8080,http://127.0.0.1:8080,http://localhost:8000,http://127.0.0.1:8000",
        validation_alias="CORS_ALLOW_ORIGINS",
    )

    # 单进程滑动窗口限流；多实例部署应由网关共享限流存储。
    rate_limit_enabled: bool = Field(default=True, validation_alias="RATE_LIMIT_ENABLED")
    login_rate_limit: int = Field(default=30, validation_alias="LOGIN_RATE_LIMIT")
    chat_rate_limit: int = Field(default=120, validation_alias="CHAT_RATE_LIMIT")
    resume_rate_limit: int = Field(default=60, validation_alias="RESUME_RATE_LIMIT")

    # Relational DB: "sqlite" (default local zero-config) or "postgres"
    db_backend: str = Field(default="sqlite", validation_alias="DB_BACKEND")
    database_url: str = Field(default="postgresql://postgres:postgres@127.0.0.1:5432/aftercare", validation_alias="DATABASE_URL")
    pg_pool_min_size: int = Field(default=1, ge=0, validation_alias="PG_POOL_MIN_SIZE")
    pg_pool_max_size: int = Field(default=10, ge=1, validation_alias="PG_POOL_MAX_SIZE")

    # Dense vector index: "chroma" (default real vector DB, embedded local disk) / "sqlite" (in-process cosine) / "pgvector"
    vector_store_backend: str = Field(default="chroma", validation_alias="VECTOR_STORE_BACKEND")
    chroma_persist_dir: str = Field(default="", validation_alias="CHROMA_PERSIST_DIR")  # empty => derived alongside sqlite db

    # Long-term cross-session memory (whitelisted facts/snapshots only, never overrides live order facts)
    long_term_memory_enabled: bool = Field(default=True, validation_alias="LONG_TERM_MEMORY_ENABLED")
    long_term_memory_limit: int = Field(default=8, validation_alias="LONG_TERM_MEMORY_LIMIT")

    # OAuth SSO (Feishu personal/team app & WeCom internal app; secrets only via env vars)
    feishu_app_id: str = Field(default="", validation_alias="FEISHU_APP_ID")
    feishu_app_secret: str = Field(default="", validation_alias="FEISHU_APP_SECRET")
    feishu_redirect_uri: str = Field(default="http://localhost:8000/api/auth/feishu/callback", validation_alias="FEISHU_REDIRECT_URI")
    feishu_scope: str = Field(default="", validation_alias="FEISHU_SCOPE")  # optional extra scopes; empty avoids 20027 if not enabled in console

    wecom_corpid: str = Field(default="", validation_alias="WECOM_CORPID")
    wecom_secret: str = Field(default="", validation_alias="WECOM_SECRET")
    wecom_agentid: str = Field(default="", validation_alias="WECOM_AGENTID")
    wecom_redirect_uri: str = Field(default="http://localhost:8000/api/auth/wecom/callback", validation_alias="WECOM_REDIRECT_URI")

    # SQLite local default (works without Docker)
    sqlite_db_path: str = Field(default="data/runtime/aftercare.db", validation_alias="SQLITE_DB_PATH")
    checkpoint_db_path: str = Field(default="data/runtime/checkpoints.db", validation_alias="CHECKPOINT_DB_PATH")

    # Chat LLM (only used when APP_MODE=live)
    llm_base_url: str = Field(default="https://api.deepseek.com", validation_alias="LLM_BASE_URL")
    llm_api_key: str = Field(default="", validation_alias="LLM_API_KEY")
    llm_model: str = Field(default="deepseek-flash", validation_alias="LLM_MODEL")
    llm_thinking_mode: str = Field(default="disabled", validation_alias="LLM_THINKING_MODE")
    llm_structured_method: str = Field(default="function_calling", validation_alias="LLM_STRUCTURED_METHOD")
    llm_timeout_seconds: float = Field(default=60.0, validation_alias="LLM_TIMEOUT_SECONDS")
    llm_max_retries: int = Field(default=2, validation_alias="LLM_MAX_RETRIES")
    llm_max_tokens: int = Field(default=800, validation_alias="LLM_MAX_TOKENS")
    llm_call_budget: int = Field(default=60, validation_alias="LLM_CALL_BUDGET")

    # Embedding (mock_hash = deterministic test stub; local = sentence-transformers; remote_api = OpenAI-compatible)
    embedding_provider: str = Field(default="local", validation_alias="EMBEDDING_PROVIDER")
    local_embedding_backend: str = Field(default="onnx", validation_alias="LOCAL_EMBEDDING_BACKEND")
    local_embedding_model: str = Field(default="BAAI/bge-small-zh-v1.5", validation_alias="LOCAL_EMBEDDING_MODEL")
    embedding_base_url: str = Field(default="", validation_alias="EMBEDDING_BASE_URL")
    embedding_api_key: str = Field(default="", validation_alias="EMBEDDING_API_KEY")
    embedding_model: str = Field(default="", validation_alias="EMBEDDING_MODEL")
    embedding_dimension: int = Field(default=256, validation_alias="EMBEDDING_DIMENSION")

    # Reranker
    rerank_provider: str = Field(default="noop", validation_alias="RERANK_PROVIDER")
    local_rerank_model: str = Field(default="BAAI/bge-reranker-base", validation_alias="LOCAL_RERANK_MODEL")

    # Auth
    auth_secret_key: str = Field(default="local-dev-secret-change-me", validation_alias="AUTH_SECRET_KEY")
    auth_token_ttl_minutes: int = Field(default=720, validation_alias="AUTH_TOKEN_TTL_MINUTES")

    # Guardrail budgets
    max_retrieval_retry: int = Field(default=2, validation_alias="MAX_RETRIEVAL_RETRY")
    max_generation_retry: int = Field(default=1, validation_alias="MAX_GENERATION_RETRY")
    max_tool_calls: int = Field(default=4, validation_alias="MAX_TOOL_CALLS")

    # Business reference date (fixed default for deterministic demos/eval; override via AS_OF_DATE env var)
    as_of_date: str = Field(default="2026-12-24", validation_alias="AS_OF_DATE")

    # Approved LLM endpoints whitelist (comma-separated). Only these base_urls may receive prompts in live mode.
    allowed_llm_base_urls: str = Field(
        default="https://api.deepseek.com,https://api.deepseek.com/v1,https://dashscope.aliyuncs.com/compatible-mode/v1",
        validation_alias="ALLOWED_LLM_BASE_URLS",
    )

    def abs_path(self, relative_path: str) -> Path:
        p = Path(relative_path)
        if p.is_absolute():
            return p
        return (PROJECT_ROOT / p).resolve()

    def allowed_llm_whitelist(self) -> list[str]:
        return [x.strip().rstrip("/") for x in self.allowed_llm_base_urls.split(",") if x.strip()]

    def cors_origins(self) -> list[str]:
        return [x.strip() for x in self.cors_allow_origins.split(",") if x.strip()]

    def validate_auth_security(self) -> None:
        """本地演示保留默认密钥；live 或非本地环境必须显式替换后才能启动。"""
        if self.auth_secret_key == "local-dev-secret-change-me" and (
            self.app_mode.lower() == "live" or self.app_env.lower() not in {"local", "dev", "development", "test"}
        ):
            raise RuntimeError("AUTH_SECRET_KEY 仍为公开默认值，拒绝在 live 或非本地环境启动，请设置独立密钥")


@lru_cache
def get_settings() -> Settings:
    return Settings()


def settings_without_env_cache(**overrides) -> Settings:
    """测试辅助：不走缓存构造独立 Settings。"""
    return Settings(**overrides)
