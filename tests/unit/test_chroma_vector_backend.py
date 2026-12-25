"""Chroma 专用向量库后端真实读写与 ACL 零泄漏测试（本地嵌入式 PersistentClient，免 Docker、零 API key）。"""
import pytest

from aftercare.infra.db import init_tables
from aftercare.infra.seed import seed_runtime_data
from aftercare.infra.settings import PROJECT_ROOT
from aftercare.retrieval.embeddings import HashEmbeddingProvider
from aftercare.retrieval.ingest import ingest_corpus
from aftercare.retrieval.service import RetrievalService
from aftercare.retrieval.store import VectorStore
from aftercare.schemas.security import AccessContext

CORPUS = PROJECT_ROOT / "data" / "corpus"


@pytest.fixture(scope="module")
def chroma_env(tmp_path_factory):
    root = tmp_path_factory.mktemp("chroma_suite")
    db_path = str(root / "rel.db")
    init_tables(db_path)
    seed_runtime_data(db_path)
    chroma_dir = str(root / "chroma_data")
    emb = HashEmbeddingProvider(256)
    store = VectorStore(db_path, backend="chroma", chroma_dir=chroma_dir)
    ingest_corpus(store, CORPUS, emb, db_path=db_path)
    rs = RetrievalService(store, emb)
    return store, rs, db_path, chroma_dir, emb


def test_chroma_really_stores_vectors_and_persists_across_instances(chroma_env):
    store, _rs, db_path, chroma_dir, _emb = chroma_env
    assert store.backend == "chroma"
    assert store.chroma_index.count() >= 20, "Chroma 向量库内应存有全部切片向量"

    # 全新 VectorStore 实例指向同一 Chroma 目录（不重新入库）直接查询，证明向量持久化在 Chroma 而非临时变量
    fresh_store = VectorStore(db_path, backend="chroma", chroma_dir=chroma_dir)
    fresh_store.refresh_index()
    alice = AccessContext(user_id="u-alice", username="alice", role="agent_staff", dept="service", clearance=1)
    res = fresh_store.dense_search(HashEmbeddingProvider(256).embed(["US 退货窗口"])[0], alice, top_k=5)
    assert len(res) > 0


def test_chroma_acl_zero_leak_dense_and_hybrid(chroma_env):
    store, rs, _db_path, _cdir, emb = chroma_env
    alice = AccessContext(user_id="u-alice", username="alice", role="agent_staff", dept="service", clearance=1)
    fin = AccessContext(user_id="u-fin", username="fin_mgr", role="finance_mgr", dept="finance", clearance=2)

    queries = ["渠道结算底价 成本", "SOP 内部 接待 规范", "退货政策 旧版 15 天", "2027 拟生效政策", "退货窗口"]
    for q in queries:
        qv = emb.embed([q])[0]
        for u in (alice,):
            d = store.dense_search(qv, u, top_k=30)
            h = rs.search(q, u, top_k=30, top_n=15)
            for items in (d, h):
                ids = {c.doc_id for c in items}
                assert "policy_finance_settlement" not in ids
                assert "policy_us_returns_v0" not in ids, "归档状态在 Chroma 预过滤中不得返回"
                assert "policy_us_returns_2027" not in ids, "未来生效日期在 Chroma 预过滤中不得返回"

        # 角色数组白名单复核：fin_mgr 密级为 2，但内部 SOP allowed_roles 不含 finance_mgr，对 fin_mgr 同样不可见
        fin_dense = store.dense_search(emb.embed(["SOP 内部 接待 规范"])[0], fin, top_k=30)
        assert "sop_internal_service" not in {c.doc_id for c in fin_dense}
        fin_all = store.dense_search(emb.embed(["渠道结算底价 成本"])[0], fin, top_k=30)
        assert "policy_finance_settlement" in {c.doc_id for c in fin_all}, "财务经理应能看到本部门 L2 底价文档（正向对照）"


def test_chroma_switch_from_sqlite_backend_auto_populates(tmp_path):
    """模拟同一关系库先从 sqlite 向量后端切到 Chroma：has_doc_vectors 守卫自动触发重算进 Chroma。"""
    db_path = str(tmp_path / "switch.db")
    init_tables(db_path)
    emb = HashEmbeddingProvider(256)
    s_sql = VectorStore(db_path, backend="sqlite", chroma_dir=str(tmp_path / "ch"))
    ingest_corpus(s_sql, CORPUS, emb, db_path=db_path)
    assert s_sql.dense_search(emb.embed(["退货"])[0], AccessContext(user_id="u", username="a", role="agent_staff", dept="service", clearance=1), top_k=3)

    # 切到 Chroma：哈希虽然已存在，但 Chroma 中无向量，ingest_corpus 必须检测出来并自动补齐
    s_ch = VectorStore(db_path, backend="chroma", chroma_dir=str(tmp_path / "ch"))
    stats = ingest_corpus(s_ch, CORPUS, emb, db_path=db_path)
    assert stats["updated"] > 0
    assert s_ch.chroma_index.count() > 0
    # 再跑一次完全幂等跳过
    stats2 = ingest_corpus(s_ch, CORPUS, emb, db_path=db_path)
    assert stats2["updated"] == 0 and stats2["skipped"] == stats2["total_docs"]


@pytest.mark.skipif(__import__("os").environ.get("RUN_ONNX_TESTS") != "1", reason="设 RUN_ONNX_TESTS=1 时启用真实 ONNX 向量 + Chroma 语义测试")
def test_chroma_with_real_local_onnx_embeddings(tmp_path):
    from aftercare.retrieval.embeddings import LocalOnnxEmbedding

    db_path = str(tmp_path / "onnx_chroma.db")
    init_tables(db_path)
    emb = LocalOnnxEmbedding(model_dir=PROJECT_ROOT / "data" / "models" / "bge-small-zh-v1.5-onnx")
    store = VectorStore(db_path, backend="chroma", chroma_dir=str(tmp_path / "ch_onnx"))
    ingest_corpus(store, CORPUS, emb, db_path=db_path)
    rs = RetrievalService(store, emb)
    alice = AccessContext(user_id="u-alice", username="alice", role="agent_staff", dept="service", clearance=1)
    res = rs.search("美站退货窗口期限是多少天", access=alice, site="US", top_n=5)
    assert any(c.doc_id == "policy_us_returns" for c in res)
