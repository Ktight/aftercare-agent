"""统一检索门面：稠密 + BM25 双路召回、RRF 融合、可选重排，权限预过滤不可绕过。"""
from typing import Any

from aftercare.infra.settings import get_settings
from aftercare.retrieval.embeddings import EmbeddingProvider
from aftercare.retrieval.rerank import NoopReranker
from aftercare.retrieval.store import VectorStore
from aftercare.schemas.retrieval import RetrievedChunk
from aftercare.schemas.security import AccessContext


def rrf_fuse(
    dense_list: list[RetrievedChunk],
    bm25_list: list[RetrievedChunk],
    k: int = 60,
) -> list[RetrievedChunk]:
    """Reciprocal Rank Fusion：score(d) = sum(1 / (k + rank))，按名次融合不依赖分数尺度。"""
    merged: dict[str, RetrievedChunk] = {}
    scores: dict[str, float] = {}

    for rank, c in enumerate(dense_list, start=1):
        scores[c.chunk_id] = scores.get(c.chunk_id, 0.0) + 1.0 / (k + rank)
        merged[c.chunk_id] = c.model_copy(deep=True)
        merged[c.chunk_id].dense_score = c.dense_score

    for rank, c in enumerate(bm25_list, start=1):
        scores[c.chunk_id] = scores.get(c.chunk_id, 0.0) + 1.0 / (k + rank)
        if c.chunk_id in merged:
            merged[c.chunk_id].bm25_score = c.bm25_score
            merged[c.chunk_id].retrieval_source.append("bm25")
        else:
            merged[c.chunk_id] = c.model_copy(deep=True)

    out = list(merged.values())
    for c in out:
        c.rrf_score = round(scores[c.chunk_id], 6)
    out.sort(key=lambda x: x.rrf_score or 0.0, reverse=True)
    return out


class RetrievalService:
    def __init__(self, store: VectorStore, embedder: EmbeddingProvider, reranker=None):
        self.store = store
        self.embedder = embedder
        self.reranker = reranker or NoopReranker()
        self.store.refresh_index()

    def _retrieve_pools(
        self,
        query: str,
        access: AccessContext,
        top_k: int,
        site: str | None,
        as_of_date: str | None,
        doc_types: list[str] | None,
        use_site_filter: bool = True,
    ) -> tuple[list[RetrievedChunk], list[RetrievedChunk], list[RetrievedChunk]]:
        query_vec = self.embedder.embed([query])[0]
        # ACL 权限过滤永远强制开启；use_site_filter 仅供离线消融开关站点过滤
        dense = self.store.dense_search(
            query_vec, access, top_k=top_k, site=site, as_of_date=as_of_date,
            doc_types=doc_types, use_site_filter=use_site_filter,
        )
        bm25 = self.store.bm25.search(
            query, access, top_k=top_k, site=site if use_site_filter else None,
            as_of_date=as_of_date, doc_types=doc_types, use_site_filter=use_site_filter,
        )
        rrf = rrf_fuse(dense, bm25)
        return dense, bm25, rrf

    def search(
        self,
        query: str,
        access: AccessContext,
        site: str | None = None,
        as_of_date: str | None = None,
        doc_types: list[str] | None = None,
        top_k: int = 20,
        top_n: int = 5,
        rerank: bool = True,
    ) -> list[RetrievedChunk]:
        """Graph 与 API 正式检索入口：强制 ACL + 站点 + 生效日期过滤（as_of_date 省略时回落配置基准日期，绝不放开未生效政策）。"""
        as_of_date = as_of_date or get_settings().as_of_date
        _dense, _bm25, rrf = self._retrieve_pools(query, access, top_k, site, as_of_date, doc_types)
        pool_size = max(top_n * 3, 12)
        pool = rrf[:pool_size]
        if rerank:
            final = self.reranker.rerank(query, pool, top_n)
        else:
            final = pool[:top_n]
        return final

    def debug_search(
        self,
        query: str,
        access: AccessContext,
        site: str | None = None,
        top_k: int = 10,
        top_n: int = 5,
        rerank: bool = True,
        as_of_date: str | None = None,
    ) -> dict[str, list[dict[str, Any]]]:
        """供前端检索调试台展示四路结果。注意：无论参数如何，ACL 权限与生效日期过滤永远开启！"""
        as_of_date = as_of_date or get_settings().as_of_date
        dense, bm25, rrf = self._retrieve_pools(query, access, top_k, site, as_of_date, None)
        final = self.reranker.rerank(query, rrf[: max(top_n * 3, 12)], top_n) if rerank else rrf[:top_n]

        def serialize(items: list[RetrievedChunk]) -> list[dict[str, Any]]:
            return [
                {
                    "chunk_id": c.chunk_id,
                    "doc_id": c.doc_id,
                    "section_path": c.section_path,
                    "site": c.site,
                    "doc_type": c.doc_type,
                    "classification": c.classification,
                    "text": c.text,
                    "dense_score": c.dense_score,
                    "bm25_score": c.bm25_score,
                    "rrf_score": c.rrf_score,
                    "rerank_score": c.rerank_score,
                    "score": c.rerank_score if c.rerank_score is not None else c.rrf_score,
                    "retrieval_source": c.retrieval_source,
                }
                for c in items
            ]

        return {
            "dense_results": serialize(dense),
            "bm25_results": serialize(bm25),
            "rrf_results": serialize(rrf),
            "final_results": serialize(final),
        }
