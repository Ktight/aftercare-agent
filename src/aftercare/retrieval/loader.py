"""知识语料加载（读取来源权限登记表与正文，缺 ACL 必填字段直接拒绝）。"""
import json
from pathlib import Path
from typing import Any

REQUIRED_META_KEYS = ["doc_id", "file", "site", "doc_type", "effective_date", "classification", "allowed_roles", "allowed_depts"]


def load_corpus(corpus_dir: str | Path) -> list[dict[str, Any]]:
    corpus_path = Path(corpus_dir)
    src_file = corpus_path / "sources.json"
    if not src_file.exists():
        raise FileNotFoundError(f"缺少知识来源权限登记表：{src_file}")
    raw = json.loads(src_file.read_text(encoding="utf-8")).get("documents", {})

    items: list[dict[str, Any]] = []
    for key, meta in raw.items():
        missing = [k for k in REQUIRED_META_KEYS if k not in meta]
        if missing:
            raise ValueError(f"文档 {key} 缺少必填权限/元数据字段（默认拒绝入库 Fail-Closed）：{missing}")
        md_file = corpus_path / meta["file"]
        text = md_file.read_text(encoding="utf-8")
        items.append({
            "doc_id": meta["doc_id"],
            "meta": meta,
            "raw_text": text,
        })
    return items
