"""知识切片与检索结果契约。"""
from pydantic import BaseModel, Field

from aftercare.schemas.common import DocSite, DocType


class ChunkMetadata(BaseModel):
    chunk_id: str
    doc_id: str
    text: str
    site: DocSite
    doc_type: DocType
    section_path: str
    version: str = "1.0"
    effective_date: str = Field(description="ISO 日期 YYYY-MM-DD")
    source_name: str
    source_url: str = "internal-synthetic"
    tenant_id: str = "local"
    classification: int = Field(default=0, ge=0, le=2)
    status: str = "active"
    allowed_roles: list[str] = Field(default_factory=list)
    allowed_depts: list[str] = Field(default_factory=list)


class RetrievedChunk(BaseModel):
    chunk_id: str
    doc_id: str
    text: str
    site: DocSite
    doc_type: DocType
    section_path: str
    version: str = "1.0"
    effective_date: str
    source_name: str
    source_url: str = "internal-synthetic"
    tenant_id: str = "local"
    classification: int = 0
    status: str = "active"
    allowed_roles: list[str] = Field(default_factory=list)
    allowed_depts: list[str] = Field(default_factory=list)

    dense_score: float | None = None
    bm25_score: float | None = None
    rrf_score: float | None = None
    rerank_score: float | None = None
    retrieval_source: list[str] = Field(default_factory=list)
