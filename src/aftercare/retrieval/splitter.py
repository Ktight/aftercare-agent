"""按 Markdown 标题层级做结构化条款切片，保留 section_path 与父文档 ACL。"""
import hashlib
import re
from typing import Any

from aftercare.schemas.retrieval import ChunkMetadata

MAX_CHUNK_CHARS = 650


def _split_long_text(text: str, max_chars: int = MAX_CHUNK_CHARS) -> list[str]:
    if len(text) <= max_chars:
        return [text]
    parts = re.split(r"(?<=[。；])|\n+", text)
    out = []
    cur = ""
    for p in parts:
        if not p.strip():
            continue
        if len(cur) + len(p) > max_chars and cur:
            out.append(cur.strip())
            cur = p
        else:
            cur += p
    if cur.strip():
        out.append(cur.strip())
    return out


def split_document(raw_item: dict[str, Any]) -> list[ChunkMetadata]:
    meta = raw_item["meta"]
    doc_id = meta["doc_id"]
    lines = raw_item["raw_text"].splitlines()

    doc_title = ""
    current_h2 = ""
    sections: list[tuple[str, list[str]]] = []
    cur_lines: list[str] = []

    def flush():
        nonlocal cur_lines
        body = "\n".join(cur_lines).strip()
        if body:
            sec_path = " > ".join([p for p in (doc_title, current_h2) if p]) or doc_title or doc_id
            sections.append((sec_path, body))
        cur_lines = []

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("# "):
            flush()
            doc_title = stripped[2:].strip()
        elif stripped.startswith("## ") or stripped.startswith("### "):
            flush()
            heading = stripped.lstrip("#").strip()
            # 三级标题拼在二级标题后，保持层级路径可读
            current_h2 = heading if not stripped.startswith("### ") or not current_h2 else f"{current_h2} / {heading}"
        else:
            cur_lines.append(line)
    flush()

    # 如果正文没有任何小标题，按全文切一段
    if not sections and raw_item["raw_text"].strip():
        sections.append((doc_title or doc_id, raw_item["raw_text"].strip()))

    chunks: list[ChunkMetadata] = []
    idx = 0
    for sec_path, body in sections:
        for piece in _split_long_text(body):
            h = hashlib.sha256(piece.encode("utf-8")).hexdigest()[:8]
            chunk_id = f"{doc_id}:{idx}:{h}"
            idx += 1
            chunks.append(
                ChunkMetadata(
                    chunk_id=chunk_id,
                    doc_id=doc_id,
                    text=piece,
                    site=meta["site"],
                    doc_type=meta["doc_type"],
                    section_path=sec_path,
                    version=str(meta.get("version", "1.0")),
                    effective_date=meta["effective_date"],
                    source_name=meta.get("source_name", doc_id),
                    source_url=meta.get("source_url", "internal-synthetic"),
                    tenant_id=meta.get("tenant_id", "local"),
                    classification=int(meta["classification"]),
                    status=str(meta.get("status", "active")),
                    allowed_roles=list(meta["allowed_roles"]),
                    allowed_depts=list(meta["allowed_depts"]),
                )
            )
    # 给 chunk 字典附上 status（运行时从 meta 透传，用于过滤 archived 旧版文档）
    return chunks
