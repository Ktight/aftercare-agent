"""免费本地 ONNX 向量模型语义效果与 ACL 联合测试（使用本地已缓存权重，零 API key）。"""
import math
import os

import pytest

from aftercare.infra.settings import PROJECT_ROOT
from aftercare.retrieval.embeddings import LocalOnnxEmbedding
from aftercare.retrieval.ingest import ingest_corpus
from aftercare.retrieval.service import RetrievalService
from aftercare.retrieval.store import VectorStore
from aftercare.schemas.security import AccessContext


@pytest.fixture(scope="module")
def onnx_embedder():
    if os.environ.get("RUN_ONNX_TESTS", "0") != "1":
        pytest.skip("默认离线单测不加载向量模型；设 RUN_ONNX_TESTS=1 可启用本地免费 ONNX 模型语义测试")
    emb = LocalOnnxEmbedding(model_dir=PROJECT_ROOT / "data" / "models" / "bge-small-zh-v1.5-onnx")
    model_file = emb.model_dir / "onnx" / "model_quantized.onnx"
    if not model_file.exists():
        # 权重未预下载时允许自动下载（约 24MB）；若离线环境下载失败则跳过该模块测试
        try:
            return emb if emb.embed(["测试"]) else pytest.skip("模型不可用")
        except Exception as e:
            pytest.skip(f"本地 ONNX 模型权重未就绪且当前无法下载，跳过语义模型测试：{e}")
    # 触发加载与维度自检
    vecs = emb.embed(["测试向量维度"])
    assert len(vecs[0]) == 512
    return emb


def test_onnx_embedding_semantic_signal_and_normalization(onnx_embedder):
    q, us_doc, unrelated = onnx_embedder.embed([
        "US 站退货窗口是多少天",
        "US 站自商品签收之日起提供 30 天无理由退货窗口",
        "香蕉的种植方法与土壤肥力管理技术规范",
    ])
    for v in (q, us_doc, unrelated):
        assert len(v) == 512
        assert math.isclose(sum(x * x for x in v) ** 0.5, 1.0, abs_tol=1e-4)  # L2 归一化
    sim_same = sum(a * b for a, b in zip(q, us_doc))
    sim_diff = sum(a * b for a, b in zip(q, unrelated))
    assert sim_same > sim_diff + 0.2, f"语义区分度异常：相关={sim_same:.3f}, 无关={sim_diff:.3f}"


def test_onnx_retrieval_respects_acl_and_site(onnx_embedder, db_path):
    store = VectorStore(db_path)
    ingest_corpus(store, PROJECT_ROOT / "data" / "corpus", onnx_embedder, db_path=db_path)
    rs = RetrievalService(store, onnx_embedder)
    alice = AccessContext(user_id="u-alice", username="alice", role="agent_staff", dept="service", clearance=1)

    res = rs.search("US 站退货窗口多少天", access=alice, site="US", doc_types=["policy", "faq"], top_n=5)
    assert len(res) > 0
    for c in res:
        assert c.site in ("US", "ALL")
        assert c.classification <= 1
        assert c.doc_id != "policy_us_returns_v0"
