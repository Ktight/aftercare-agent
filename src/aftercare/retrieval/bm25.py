"""进程内 BM25 稀疏索引（不可变快照整体替换，过滤在截断 top_k 之前）。"""
import re
from typing import Any

import jieba
from rank_bm25 import BM25Okapi

from aftercare.infra.db import parse_json_list
from aftercare.schemas.retrieval import RetrievedChunk
from aftercare.schemas.security import AccessContext
from aftercare.security.policy import is_chunk_allowed


def tokenize(text: str) -> list[str]:
    text = (text or "").lower()
    tokens: list[str] = []
    # 英文与数字整词保留
    for word in re.findall(r"[a-z0-9_]+", text):
        if len(word) >= 2:
            tokens.append(word)
    # 中文：jieba 分词 + 相邻双字 bigram，提高口语重叠召回
    cn_segments = re.findall(r"[一-鿿]+", text)
    for seg in cn_segments:
        for w in jieba.lcut(seg):
            if len(w.strip()) >= 2:
                tokens.append(w.strip())
        for i in range(len(seg) - 1):
            tokens.append(seg[i : i + 2])
    return tokens


class BM25Index:
    def __init__(self):
        self._snapshot: tuple[list[dict], Any] = ([], None)

    def rebuild(self, rows: list[dict[str, Any]]) -> None:
        """在局部变量构建完整新索引后一次性替换引用，读者不会看到半更新状态。"""
        corpus_tokens = [tokenize(r["text"] + " " + r.get("section_path", "")) for r in rows]
        bm25 = BM25Okapi(corpus_tokens) if corpus_tokens else None
        snapshot_rows = [dict(r) for r in rows]
        self._snapshot = (snapshot_rows, bm25)

    def search(
        self,
        query: str,
        access: AccessContext,
        top_k: int = 20,
        site: str | None = None,
        as_of_date: str | None = None,
        doc_types: list[str] | None = None,
        use_site_filter: bool = True,
    ) -> list[RetrievedChunk]:
        rows, bm25 = self._snapshot
        if not rows or bm25 is None:
            return []
        scores = bm25.get_scores(tokenize(query))
        candidates: list[tuple[float, int]] = []
        for i, sc in enumerate(scores):
            r = rows[i]
            # ACL 权限与 status 永远检查；site 只在 use_site_filter 开启时限制
            effective_site = site if use_site_filter else None
            if not is_chunk_allowed(r, access, effective_site, as_of_date, doc_types):
                continue
            if sc > 0.01:
                candidates.append((float(sc), i))
        candidates.sort(key=lambda x: x[0], reverse=True)
        out: list[RetrievedChunk] = []
        for sc, idx in candidates[:top_k]:
            r = rows[idx]
            fields = {k: r[k] for k in (
                        "chunk_id", "doc_id", "text", "site", "doc_type", "section_path", "version",
                        "effective_date", "source_name", "source_url", "tenant_id", "classification",
                        "status", "allowed_roles", "allowed_depts",
            ) if k in r}
            fields["allowed_roles"] = parse_json_list(fields.get("allowed_roles")) if isinstance(fields.get("allowed_roles"), str) else (fields.get("allowed_roles") or [])
            fields["allowed_depts"] = parse_json_list(fields.get("allowed_depts")) if isinstance(fields.get("allowed_depts"), str) else (fields.get("allowed_depts") or [])
            out.append(
                RetrievedChunk(**fields, bm25_score=round(sc, 4), retrieval_source=["bm25"])
            )
        return out
