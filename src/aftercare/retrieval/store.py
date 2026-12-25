"""向量存储门面：支持 Chroma（专用向量库，默认）、pgvector（PostgreSQL + pgvector 扩展）与 SQLite 内置余弦（测试兜底）。

元数据与 BM25 稀疏索引保存在统一关系库（chunks 表）中，保证多后端下 BM25/ACL 语义一致；
稠密向量由所选后端保存与召回，ACL 权限与状态预过滤在所有后端中均强制开启。
"""
import json
from pathlib import Path
from typing import Any

from aftercare.infra.db import (
    db_file_path,
    get_conn,
    get_postgres_dsn,
    is_postgres_target,
    parse_json_list,
    rows_to_dicts,
)
from aftercare.infra.settings import get_settings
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
    def __init__(self, db_path=None, backend: str | None = None, chroma_dir: str | None = None):
        settings = get_settings()
        self.settings = settings
        self.is_pg = is_postgres_target(db_path)
        if self.is_pg:
            self.db_path = get_postgres_dsn(db_path, settings=settings)
        else:
            self.db_path = str(db_file_path(override=db_path)) if db_path is not None else str(db_file_path(settings))
        self.backend = (backend or settings.vector_store_backend or "chroma").lower()
        if self.backend == "pgvector" and not self.is_pg:
            raise ValueError("VECTOR_STORE_BACKEND=pgvector 需要 DB_BACKEND=postgres（或传入 postgres:// 连接串），当前为 SQLite")
        self.bm25 = BM25Index()
        self._chroma = None

        if chroma_dir:
            self.chroma_dir = str(chroma_dir)
        elif settings.chroma_persist_dir:
            self.chroma_dir = str(settings.abs_path(settings.chroma_persist_dir))
        else:
            if self.is_pg:
                self.chroma_dir = str(settings.abs_path("data/runtime/chroma_pg"))
            else:
                p = Path(self.db_path)
                self.chroma_dir = str(p.parent / f"{p.stem}_chroma")

    @property
    def chroma_index(self):
        if self._chroma is None:
            from aftercare.retrieval.vector_backends import ChromaDenseIndex
            self._chroma = ChromaDenseIndex(self.chroma_dir)
        return self._chroma

    def refresh_index(self) -> int:
        """从关系库统一重建内存 BM25 索引（保持与向量库同源的权限元数据）。"""
        with get_conn(self.db_path) as conn:
            rows = rows_to_dicts(conn.execute("SELECT * FROM chunks").fetchall())
        self.bm25.rebuild(rows)
        return len(rows)

    def count_chunks(self) -> int:
        with get_conn(self.db_path) as conn:
            return int(conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])

    def has_doc_vectors(self, doc_id: str) -> bool:
        """检查该文档在当前稠密向量后端中是否确实存有向量（切换后端时避免哈希命中但向量库为空）。"""
        if self.backend == "chroma":
            return self.chroma_index.has_doc(doc_id)
        with get_conn(self.db_path) as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM chunks WHERE doc_id = ? AND embedding IS NOT NULL AND embedding <> '[]'",
                (doc_id,),
            ).fetchone()
            return int(row[0]) > 0

    def get_doc_combined_hash(self, doc_id: str) -> str | None:
        with get_conn(self.db_path) as conn:
            row = conn.execute("SELECT combined_hash FROM doc_hashes WHERE doc_id = ?", (doc_id,)).fetchone()
            return row[0] if row else None

    def upsert_document(
        self,
        doc_id: str,
        chunks: list[ChunkMetadata],
        embeddings: list[list[float]],
        combined_hash: str,
        status: str = "active",
    ) -> str:
        """事务内先删后插；若组合哈希未变跳过；同步写入稠密向量后端并刷新 BM25。"""
        if len(chunks) != len(embeddings):
            raise ValueError("chunks 数量与向量数量不一致")
        if self.get_doc_combined_hash(doc_id) == combined_hash and self.has_doc_vectors(doc_id):
            self.refresh_index()
            return "skipped"

        store_vec_in_sql = self.backend in ("sqlite", "pgvector")

        with get_conn(self.db_path) as conn:
            conn.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
            rows_params = []
            for c, emb in zip(chunks, embeddings):
                cd = c.model_dump()
                cd["status"] = status
                emb_val = json.dumps(emb) if store_vec_in_sql else "[]"
                rows_params.append((
                    cd["chunk_id"], cd["doc_id"], cd["text"], cd["site"], cd["doc_type"], cd["section_path"],
                    cd["version"], cd["effective_date"], cd["source_name"], cd["source_url"], cd["tenant_id"],
                    cd["classification"], cd["status"], json.dumps(cd["allowed_roles"], ensure_ascii=False),
                    json.dumps(cd["allowed_depts"], ensure_ascii=False), emb_val, combined_hash,
                ))
            conn.executemany(
                """
                INSERT INTO chunks (
                    chunk_id, doc_id, text, site, doc_type, section_path, version, effective_date,
                    source_name, source_url, tenant_id, classification, status, allowed_roles, allowed_depts,
                    embedding, combined_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows_params,
            )
            conn.execute(
                "INSERT INTO doc_hashes (doc_id, combined_hash) VALUES (?, ?) "
                "ON CONFLICT(doc_id) DO UPDATE SET combined_hash=excluded.combined_hash",
                (doc_id, combined_hash),
            )

        if self.backend == "chroma":
            self.chroma_index.upsert_document(doc_id, chunks, embeddings, status=status)

        self.refresh_index()
        return "updated"

    def delete_document(self, doc_id: str) -> None:
        with get_conn(self.db_path) as conn:
            conn.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
            conn.execute("DELETE FROM doc_hashes WHERE doc_id = ?", (doc_id,))
        if self.backend == "chroma":
            self.chroma_index.delete_doc(doc_id)
        self.refresh_index()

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
        """稠密向量检索：所有后端都强制 ACL、status 与生效日期预过滤（as_of_date 省略时回落配置基准日期）。"""
        as_of_date = as_of_date or self.settings.as_of_date
        if self.backend == "chroma":
            return self.chroma_index.search(
                query_vec, access, top_k=top_k, site=site, as_of_date=as_of_date,
                doc_types=doc_types, use_site_filter=use_site_filter,
            )
        if self.backend == "pgvector":
            return self._dense_search_pgvector(query_vec, access, top_k, site, as_of_date, doc_types, use_site_filter)
        return self._dense_search_sqlite(query_vec, access, top_k, site, as_of_date, doc_types, use_site_filter)

    def _dense_search_sqlite(self, query_vec, access, top_k, site, as_of_date, doc_types, use_site_filter) -> list[RetrievedChunk]:
        where_sql, params = build_sql_where(
            access, site, as_of_date, doc_types, use_site_filter=use_site_filter, dialect="sqlite"
        )
        with get_conn(self.db_path) as conn:
            rows = rows_to_dicts(conn.execute(f"SELECT * FROM chunks WHERE {where_sql}", params).fetchall())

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

    def _dense_search_pgvector(self, query_vec, access, top_k, site, as_of_date, doc_types, use_site_filter) -> list[RetrievedChunk]:
        """pgvector 原生余弦距离排序：全部 ACL 与状态条件在 ORDER BY ... LIMIT 之前以 SQL WHERE 完成预过滤。"""
        where_sql, params = build_sql_where(
            access, site, as_of_date, doc_types, use_site_filter=use_site_filter, dialect="postgres"
        )
        q_lit = "[" + ",".join(f"{float(x):.8f}" for x in query_vec) + "]"
        all_params = [q_lit] + list(params) + [q_lit, int(top_k)]
        sql = (
            "SELECT *, (1 - (CAST(embedding AS vector) <=> CAST(? AS vector))) AS _sim "
            f"FROM chunks WHERE {where_sql} AND embedding IS NOT NULL AND embedding <> '[]' "
            "ORDER BY (CAST(embedding AS vector) <=> CAST(? AS vector)) ASC LIMIT ?"
        )
        with get_conn(self.db_path) as conn:
            rows = rows_to_dicts(conn.execute(sql, all_params).fetchall())
        out = []
        for r in rows:
            rc = _to_retrieved(r)
            rc.dense_score = round(float(r.get("_sim") or 0.0), 4)
            rc.retrieval_source = ["dense"]
            out.append(rc)
        return out


def _build_date_only_where(as_of_date: str | None, doc_types: list[str] | None) -> tuple[str, list[Any]]:
    clauses = ["status = 'active'"]
    params: list[Any] = []
    if as_of_date is not None:
        clauses.append("effective_date <= ?")
        params.append(as_of_date)
    if doc_types:
        clauses.append("doc_type IN (" + ",".join("?" for _ in doc_types) + ")")
        params.extend(doc_types)
    return " AND ".join(clauses), params
