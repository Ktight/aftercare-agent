"""专用向量数据库索引后端：Chroma（本地嵌入式持久化，免 Docker）与 pgvector 辅助函数。

设计要点：
- 不依赖向量库内置默认 Embedding 模型（避免 Chroma 首次运行去外网下载它自带的模型），始终传入本项目自有向量。
- ACL 过滤口径与现有 is_chunk_allowed 完全一致；标量条件（租户/密级/状态/生效日期/站点/类型）下推到 Chroma where 预过滤，
  角色/部门数组白名单在候选池截断 top_k 之前用统一 is_chunk_allowed 完成收敛，保证最终返回结果 0 越权泄漏。
"""
import json
from pathlib import Path
from typing import Any

from aftercare.schemas.retrieval import ChunkMetadata, RetrievedChunk
from aftercare.schemas.security import AccessContext
from aftercare.security.policy import is_chunk_allowed


class ChromaDenseIndex:
    """基于 ChromaDB PersistentClient 的稠密向量索引（数据持久化在本地磁盘目录）。"""

    def __init__(self, persist_dir: str | Path, collection_name: str = "aftercare_chunks"):
        self.persist_dir = str(persist_dir)
        self.collection_name = collection_name
        Path(self.persist_dir).mkdir(parents=True, exist_ok=True)
        self._client = None
        self._collection = None

    def _get_collection(self):
        if self._collection is None:
            import chromadb

            self._client = chromadb.PersistentClient(path=self.persist_dir)
            self._collection = self._client.get_or_create_collection(
                name=self.collection_name,
                embedding_function=None,  # 关键：禁用默认模型，只使用项目自有 ONNX 向量
                metadata={"hnsw:space": "cosine"},
            )
        return self._collection

    def upsert_document(self, doc_id: str, chunks: list[ChunkMetadata], embeddings: list[list[float]], status: str = "active") -> None:
        if len(chunks) != len(embeddings):
            raise ValueError("chunks 数量与向量数量不一致")
        col = self._get_collection()
        col.delete(where={"doc_id": {"$eq": doc_id}})
        if not chunks:
            return
        metadatas = []
        for c in chunks:
            d = c.model_dump()
            metadatas.append({
                "doc_id": str(d["doc_id"]),
                "site": str(d["site"]),
                "doc_type": str(d["doc_type"]),
                "section_path": str(d["section_path"]),
                "version": str(d.get("version", "1.0")),
                "effective_date": str(d["effective_date"]),
                # Chroma $lte 仅支持数值，把 ISO 日期映射为 YYYYMMDD 整数用于向量库原生数值预过滤
                # Chroma $lte 仅支持数值，把 ISO 日期映射为 YYYYMMDD 整数用于向量库原生数值预过滤
                "effective_ts": int(str(d["effective_date"]).replace("-", "")),
                "source_name": str(d["source_name"]),
                "source_url": str(d.get("source_url", "internal-synthetic")),
                "tenant_id": str(d.get("tenant_id", "local")),
                "classification": int(d.get("classification", 0)),
                "status": str(status),
                # Chroma metadata 值不支持列表，序列化为 JSON 字符串保存
                "allowed_roles_json": json.dumps(d.get("allowed_roles") or [], ensure_ascii=False),
                "allowed_depts_json": json.dumps(d.get("allowed_depts") or [], ensure_ascii=False),
            })
        # 分批 upsert（每批 200 条，远低于 Chroma 单批上限）
        ids_all = [c.chunk_id for c in chunks]
        docs_all = [c.text for c in chunks]
        for i in range(0, len(ids_all), 200):
            col.upsert(
                ids=ids_all[i : i + 200],
                embeddings=embeddings[i : i + 200],
                documents=docs_all[i : i + 200],
                metadatas=metadatas[i : i + 200],
            )

    def delete_doc(self, doc_id: str) -> None:
        self._get_collection().delete(where={"doc_id": {"$eq": doc_id}})

    def count(self) -> int:
        return int(self._get_collection().count())

    def has_doc(self, doc_id: str) -> bool:
        col = self._get_collection()
        res = col.get(where={"doc_id": {"$eq": doc_id}}, limit=1, include=[])
        return bool((res.get("ids") or []))

    def clear_all(self) -> None:
        col = self._get_collection()
        res = col.get(include=[])
        ids = res.get("ids") or []
        if ids:
            for i in range(0, len(ids), 500):
                col.delete(ids=ids[i : i + 500])

    def search(
        self,
        query_vec: list[float],
        access: AccessContext,
        top_k: int = 20,
        site: str | None = None,
        as_of_date: str | None = None,
        doc_types: list[str] | None = None,
        use_site_filter: bool = True,
    ) -> list[RetrievedChunk]:
        col = self._get_collection()
        conditions: list[dict[str, Any]] = [
            {"tenant_id": {"$eq": access.tenant_id}},
            {"classification": {"$lte": access.clearance}},
            {"status": {"$eq": "active"}},
        ]
        if as_of_date:
            conditions.append({"effective_ts": {"$lte": int(str(as_of_date).replace("-", ""))}})
        if use_site_filter and site:
            conditions.append({"site": {"$in": [site, "ALL"]}})
        if doc_types:
            conditions.append({"doc_type": {"$in": list(doc_types)}})
        where = conditions[0] if len(conditions) == 1 else {"$and": conditions}

        # 候选池过采样：为角色/部门 JSON 数组白名单保留充足合法候选，截断前完成统一 ACL 复核
        total = max(col.count(), 1)
        n_results = min(max(top_k * 10, 120), total)
        res = col.query(
            query_embeddings=[query_vec],
            n_results=n_results,
            where=where,
            include=["documents", "metadatas", "distances"],
        )
        ids_l = (res.get("ids") or [[]])[0]
        docs_l = (res.get("documents") or [[]])[0]
        metas_l = (res.get("metadatas") or [[]])[0]
        dists_l = (res.get("distances") or [[]])[0]

        out: list[RetrievedChunk] = []
        for cid, text, m, dist in zip(ids_l, docs_l, metas_l, dists_l):
            row = dict(m)
            row["chunk_id"] = cid
            row["text"] = text
            row["allowed_roles"] = json.loads(m.get("allowed_roles_json", "[]"))
            row["allowed_depts"] = json.loads(m.get("allowed_depts_json", "[]"))
            # 最终截断前用统一 ACL 规则复核（覆盖角色/部门数组字段）
            if not is_chunk_allowed(row, access, site if use_site_filter else None, as_of_date, doc_types):
                continue
            sim = round(1.0 - float(dist), 4)
            out.append(RetrievedChunk(**row, dense_score=sim, retrieval_source=["dense"]))
            if len(out) >= top_k:
                break
        return out
