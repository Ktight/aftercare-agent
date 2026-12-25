"""SQLite 知识切片与向量存储（SQL 权限预过滤 + BM25 内存快照同步）。"""
import json
import sqlite3
from typing import Any

from aftercare.infra.db import db_file_path, get_conn, parse_json_list, rows_to_dicts
from aftercare.retrieval.bm25 import BM25Index
from aftercare.retrieval.embeddings import cosine_similarity
from aftercare.schemas.retrieval import ChunkMetadata, RetrievedChunk
from aftercare.schemas.security import AccessContext
from aftercare.security.policy import build_sql_where

CHUNK_FIELDS = (
    "chunk_id", "doc_id", "text", "site", "doc_type", "section_path", "version",
    "effective_date", "source_name", "source_url", "tenant_id", "classification",
    "status", "allowed_roles", "allowed_depts",
)


def _to_retrieved(r: dict[str, Any]) -> RetrievedChunk:
    d = {k: r[k] for k in CHUNK_FIELDS if k in r}
    d["allowed_roles"] = parse_json_list(d.get("allowed_roles")) if isinstance(d.get("allowed_roles"), str) else (d.get("allowed_roles") or [])
    d["allowed_depts"] = parse_json_list(d.get("allowed_depts")) if isinstance(d.get("allowed_depts"), str) else (d.get("allowed_depts") or [])
    return RetrievedChunk(**d)


class VectorStore:
    def __init__(self, db_path=None):
        self.db_path = str(db_file_path(override=db_path)) if db_path is not None else str(db_file_path())
        self.bm25 = BM25Index()

    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        return conn

    def refresh_index(self) -> int:
        """从 SQLite 统一重建内存 BM25 索引（保证与向量存储同源一致）。"""
        conn = self._connect()
        try:
            rows = [dict(r) for r in conn.execute("SELECT * FROM chunks").fetchall()]
        finally:
            conn.close()
        # BM25 内 is_chunk_allowed 支持字符串数组自动解析
        self.bm25.rebuild(rows)
        return len(rows)

    def count_chunks(self) -> int:
        conn = self._connect()
        try:
            return int(conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
        finally:
            conn.close()

    def get_doc_combined_hash(self, doc_id: str) -> str | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT combined_hash FROM doc_hashes WHERE doc_id = ?", (doc_id,)).fetchone()
            return row[0] if row else None
        finally:
            conn.close()

    def upsert_document(
        self,
        doc_id: str,
        chunks: list[ChunkMetadata],
        embeddings: list[list[float]],
        combined_hash: str,
        status: str = "active",
    ) -> str:
        """事务内先删后插；若组合哈希未变跳过；提交后同步刷新内存 BM25 索引。"""
        if len(chunks) != len(embeddings):
            raise ValueError("chunks 数量与向量数量不一致")
        if self.get_doc_combined_hash(doc_id) == combined_hash:
            self.refresh_index()
            return "skipped"

        rows = []
        for c, emb in zip(chunks, embeddings):
            cd = c.model_dump()
            cd["status"] = status
            cd["embedding"] = json.dumps(emb)
            rows.append(cd)

        with get_conn(self.db_path) as conn:
            conn.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
            conn.executemany(
                """
                INSERT INTO chunks (
                    chunk_id, doc_id, text, site, doc_type, section_path, version, effective_date,
                    source_name, source_url, tenant_id, classification, status, allowed_roles, allowed_depts,
                    embedding, combined_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        d["chunk_id"], d["doc_id"], d["text"], d["site"], d["doc_type"], d["section_path"],
                        d["version"], d["effective_date"], d["source_name"], d["source_url"], d["tenant_id"],
                        d["classification"], d["status"], json.dumps(d["allowed_roles"], ensure_ascii=False),
                        json.dumps(d["allowed_depts"], ensure_ascii=False), d["embedding"], combined_hash,
                    )
                    for d in rows
                ],
            )
            conn.execute(
                "INSERT INTO doc_hashes (doc_id, combined_hash) VALUES (?, ?) "
                "ON CONFLICT(doc_id) DO UPDATE SET combined_hash=excluded.combined_hash",
                (doc_id, combined_hash),
            )
        # 事务已提交，立即同步刷新 BM25，杜绝撤权窗口
        self.refresh_index()
        return "updated"

    def dense_search(
        self,
        query_vec: list[float],
        access: AccessContext,
        top_k: int = 20,
        site: str | None = None,
        as_of_date: str | None = None,
        doc_types: list[str] | None = None,
        use_site_filter: bool = True,
    ) -> list[RetrievedChunk]:
        """SQL 先按权限与状态过滤（带 LIMIT 之前完成权限收敛），再对合法候选算向量相似度排序。ACL 永远强制开启。"""
        where_sql, params = build_sql_where(
            access, site, as_of_date, doc_types, use_site_filter=use_site_filter
        )
        conn = self._connect()
        try:
            rows = rows_to_dicts(conn.execute(f"SELECT * FROM chunks WHERE {where_sql}", params).fetchall())
        finally:
            conn.close()

        scored = []
        for r in rows:
            emb_raw = r.get("embedding")
            if not emb_raw:
                continue
            vec = json.loads(emb_raw)
            sim = cosine_similarity(query_vec, vec)
            scored.append((sim, r))
        scored.sort(key=lambda x: x[0], reverse=True)
        out = []
        for sim, r in scored[:top_k]:
            rc = _to_retrieved(r)
            rc.dense_score = round(sim, 4)
            rc.retrieval_source = ["dense"]
            out.append(rc)
        return out


def _build_date_only_where(as_of_date: str | None, doc_types: list[str] | None) -> tuple[str, list[Any]]:
    """仅供离线消融对照实验使用的不过滤站点/角色（但仍排除归档状态）的 SQL 条件。不暴露到 HTTP。"""
    clauses = ["status = 'active'"]
    params: list[Any] = []
    if as_of_date is not None:
        clauses.append("effective_date <= ?")
        params.append(as_of_date)
    if doc_types:
        clauses.append("doc_type IN (" + ",".join("?" for _ in doc_types) + ")")
        params.extend(doc_types)
    return " AND ".join(clauses), params
