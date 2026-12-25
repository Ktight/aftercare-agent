"""一键初始化本地运行环境：建表、灌种子订单与用户、导入知识库切片。"""
import argparse

from aftercare.infra.db import db_file_path
from aftercare.infra.seed import seed_runtime_data
from aftercare.infra.settings import PROJECT_ROOT, get_settings
from aftercare.retrieval.embeddings import get_embedding_provider
from aftercare.retrieval.ingest import ingest_corpus
from aftercare.retrieval.store import VectorStore


def main():
    parser = argparse.ArgumentParser(description="初始化 aftercare 本地数据库与知识库")
    parser.add_argument("--force-reingest", action="store_true", help="强制重新计算全部文档向量入库（换向量模型后使用）")
    args = parser.parse_args()

    settings = get_settings()
    is_pg = settings.db_backend.lower() == "postgres"
    db_path = settings.database_url if is_pg else str(db_file_path())
    seed_info = seed_runtime_data(db_path)

    embedder = get_embedding_provider(settings)
    store = VectorStore(db_path)
    if args.force_reingest:
        # 清空旧向量与哈希记录，保证换模型后按新维度全部重算
        from aftercare.infra.db import get_conn
        with get_conn(db_path) as conn:
            conn.execute("DELETE FROM chunks")
            conn.execute("DELETE FROM doc_hashes")
        if settings.vector_store_backend == "chroma":
            store.chroma_index.clear_all()

    stats = ingest_corpus(store, PROJECT_ROOT / "data" / "corpus", embedder, db_path=db_path)
    print("种子数据:", seed_info)
    print(f"向量提供方: {embedder.provider_name} (维度 {getattr(embedder, 'dimension', '?')})")
    print("知识库导入统计:", {k: v for k, v in stats.items() if k != "quarantine_details"})
    if stats.get("quarantined"):
        print("被隔离文档:", stats["quarantine_details"])
    print(f"关系库后端: {settings.db_backend} | 稠密向量后端: {store.backend}")
    print("当前数据库连接:", db_path)


if __name__ == "__main__":
    main()
