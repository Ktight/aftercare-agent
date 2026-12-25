"""知识库离线入库管道（白名单准入、密钥阻断隔离、PII 脱敏、组合哈希幂等、同步刷新）。"""
import hashlib
import json
from pathlib import Path

from aftercare.infra.db import get_conn, utc_now_iso
from aftercare.retrieval.embeddings import EmbeddingProvider
from aftercare.retrieval.loader import load_corpus
from aftercare.retrieval.splitter import split_document
from aftercare.retrieval.store import VectorStore
from aftercare.security.redact import redact_pii, scan_credentials


def combined_doc_hash(text: str, meta: dict, embedder_id: str = "") -> str:
    acl_part = json.dumps(
        {
            "classification": meta.get("classification"),
            "allowed_roles": meta.get("allowed_roles", []),
            "allowed_depts": meta.get("allowed_depts", []),
            "site": meta.get("site"),
            "effective_date": meta.get("effective_date"),
            "status": meta.get("status", "active"),
            "version": meta.get("version", "1.0"),
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(f"{text}|{acl_part}|{embedder_id}".encode("utf-8")).hexdigest()


def _log_quarantine(doc_id: str, hits: list[tuple[int, str]], db_path=None) -> None:
    with get_conn(db_path) as conn:
        conn.execute(
            "INSERT INTO quarantine_log (doc_id, reasons_json, created_at) VALUES (?, ?, ?)",
            (doc_id, json.dumps([{"line": ln, "pattern": name} for ln, name in hits]), utc_now_iso()),
        )


def ingest_corpus(
    store: VectorStore,
    corpus_dir: str | Path,
    embedder: EmbeddingProvider,
    db_path=None,
) -> dict:
    items = load_corpus(corpus_dir)
    stats = {"total_docs": len(items), "updated": 0, "skipped": 0, "quarantined": 0, "total_chunks_in_db": 0, "quarantine_details": []}

    for item in items:
        doc_id = item["doc_id"]
        raw_text = item["raw_text"]
        meta = item["meta"]

        # 1. 密钥扫描在切片和向量化之前：命中直接整篇阻断，绝不调用向量接口
        cred_hits = scan_credentials(raw_text)
        if cred_hits:
            _log_quarantine(doc_id, cred_hits, db_path=db_path)
            stats["quarantined"] += 1
            stats["quarantine_details"].append({"doc_id": doc_id, "hits": len(cred_hits)})
            continue

        # 2. 组合哈希判断（正文 + ACL 权限标签 + 向量模型标识）：权限收紧或换向量模型都会触发重算更新
        doc_hash = combined_doc_hash(raw_text, meta, embedder_id=getattr(embedder, "provider_name", ""))
        if store.get_doc_combined_hash(doc_id) == doc_hash and store.has_doc_vectors(doc_id):
            stats["skipped"] += 1
            continue

        # 3. PII 脱敏：在切片文本层面替换个人敏感信息，保留政策数字
        chunks = split_document(item)
        for c in chunks:
            c.text = redact_pii(c.text)

        # 4. 向量化（敏感文档前面已被阻断，不会走到这里）
        texts = [c.text for c in chunks]
        vectors = embedder.embed(texts) if texts else []
        status = store.upsert_document(
            doc_id,
            chunks,
            vectors,
            combined_hash=doc_hash,
            status=str(meta.get("status", "active")),
        )
        if status == "updated":
            stats["updated"] += 1
        else:
            stats["skipped"] += 1

    store.refresh_index()
    stats["total_chunks_in_db"] = store.count_chunks()
    return stats
