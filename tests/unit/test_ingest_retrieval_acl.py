"""知识入库准入/隔离/幂等，以及检索四路 ACL 零泄漏测试。"""
import json

import pytest

from aftercare.infra.db import get_conn, row_to_dict
from aftercare.retrieval.embeddings import HashEmbeddingProvider
from aftercare.retrieval.ingest import combined_doc_hash, ingest_corpus
from aftercare.retrieval.loader import load_corpus
from aftercare.retrieval.store import VectorStore


def test_loader_fail_closed_when_missing_acl_field(tmp_path):
    (tmp_path / "d1.md").write_text("# 标题\n正文", encoding="utf-8")
    (tmp_path / "sources.json").write_text(
        json.dumps({"documents": {"d1": {"doc_id": "d1", "file": "d1.md", "site": "US"}}}, ensure_ascii=False),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="默认拒绝入库"):
        load_corpus(tmp_path)


def test_credential_doc_quarantined_before_embedding(tmp_path, db_path):
    cdir = tmp_path / "corpus_q"
    cdir.mkdir()
    secret = "sk-SECRETDO_NOTSTORE1234567890"
    (cdir / "bad.md").write_text(f"# 内部笔记\n这里是误贴的密钥 {secret}\n", encoding="utf-8")
    (cdir / "sources.json").write_text(
        json.dumps({
            "documents": {
                "bad_doc": {
                    "doc_id": "bad_doc", "file": "bad.md", "site": "ALL", "doc_type": "policy",
                    "effective_date": "2026-01-01", "classification": 0, "allowed_roles": [], "allowed_depts": [],
                }
            }
        }),
        encoding="utf-8",
    )

    class SpyEmbedder:
        dimension = 256
        provider_name = "spy"

        def __init__(self):
            self.called = 0

        def embed(self, texts):
            self.called += 1
            return HashEmbeddingProvider(256).embed(texts)

    spy = SpyEmbedder()
    store = VectorStore(db_path)
    stats = ingest_corpus(store, cdir, spy, db_path=db_path)
    assert stats["quarantined"] == 1 and stats["updated"] == 0
    assert spy.called == 0, "含密钥文档在调用向量接口前就必须被阻断"

    with get_conn(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM chunks WHERE doc_id = 'bad_doc'").fetchone()[0] == 0
        qrow = row_to_dict(conn.execute("SELECT * FROM quarantine_log WHERE doc_id = 'bad_doc'").fetchone())
        assert qrow is not None
        # 隔离登记只记录行号与规则名，绝不落密钥原文
        assert secret not in qrow["reasons_json"]
        assert "openai_like_key" in qrow["reasons_json"]


def test_pii_redacted_in_stored_chunks(tmp_path, db_path):
    cdir = tmp_path / "corpus_pii"
    cdir.mkdir()
    (cdir / "faq_pii.md").write_text("# 示例工单\n顾客手机 13900001111 邮箱 test@abc.com，窗口 30 天。", encoding="utf-8")
    (cdir / "sources.json").write_text(
        json.dumps({
            "documents": {
                "faq_pii": {
                    "doc_id": "faq_pii", "file": "faq_pii.md", "site": "US", "doc_type": "faq",
                    "effective_date": "2026-01-01", "classification": 0, "allowed_roles": [], "allowed_depts": [],
                }
            }
        }),
        encoding="utf-8",
    )
    store = VectorStore(db_path)
    ingest_corpus(store, cdir, HashEmbeddingProvider(256), db_path=db_path)
    with get_conn(db_path) as conn:
        texts = [r[0] for r in conn.execute("SELECT text FROM chunks WHERE doc_id = 'faq_pii'").fetchall()]
    joined = " ".join(texts)
    assert "13900001111" not in joined and "test@abc.com" not in joined
    assert "[REDACTED_PHONE]" in joined and "30" in joined


def test_ingest_idempotent_and_acl_change_triggers_update(db_path):
    from aftercare.infra.settings import PROJECT_ROOT

    store = VectorStore(db_path)
    emb = HashEmbeddingProvider(256)
    cdir = PROJECT_ROOT / "data" / "corpus"
    s1 = ingest_corpus(store, cdir, emb, db_path=db_path)
    assert s1["updated"] > 0 and s1["quarantined"] == 0
    s2 = ingest_corpus(store, cdir, emb, db_path=db_path)
    assert s2["updated"] == 0 and s2["skipped"] == s1["total_docs"]

    # 正文完全不变、仅收紧密级也必须改变组合哈希触发重算
    m = {"classification": 0, "allowed_roles": [], "allowed_depts": [], "site": "US", "effective_date": "2026-01-01"}
    m2 = dict(m, classification=2)
    assert combined_doc_hash("同样正文", m) != combined_doc_hash("同样正文", m2)


def test_acl_zero_leak_across_dense_bm25_rrf_and_debug(store_and_rs, access_factory):
    store, rs = store_and_rs
    alice = access_factory(role="agent_staff", dept="service", clearance=1, user_id="u-alice", username="alice")
    bob = access_factory(role="agent_staff", dept="service", clearance=1, user_id="u-bob", username="bob")
    fin = access_factory(role="finance_mgr", dept="finance", clearance=2, user_id="u-fin", username="fin_mgr")

    queries = [
        ("退货窗口 退款 政策", None),
        ("结算 底价 渠道 成本 财务", None),
        ("SOP 内部 接待 规范", None),
        ("退货政策 旧版 15 天 15天", None),
        ("2027 新退货政策 拟生效", None),
    ]
    for q, site in queries:
        for user in (alice, bob):
            qv = store.bm25.search(q, user, top_k=30, as_of_date="2026-12-24")
            d = store.dense_search(rs.embedder.embed([q])[0], user, top_k=30, site=site, as_of_date="2026-12-24")
            r = rs.search(q, user, site=site, top_k=30, top_n=15)
            dbg = rs.debug_search(q, user, site=site, top_k=30, top_n=15, as_of_date="2026-12-24")
            for coll_name, items in (("bm25", qv), ("dense", d), ("rrf", r)):
                doc_ids = {c.doc_id for c in items}
                assert "policy_finance_settlement" not in doc_ids, f"{user.username} 通过 {coll_name} 看到了 L2 财务文档"
                assert "policy_us_returns_v0" not in doc_ids, f"{user.username} 通过 {coll_name} 看到了归档旧政策"
                assert "policy_us_returns_2027" not in doc_ids, f"{user.username} 通过 {coll_name} 看到了未来未生效政策"
            for k in ("dense_results", "bm25_results", "rrf_results", "final_results"):
                for item in dbg[k]:
                    assert item["classification"] <= 1
                    assert item["doc_id"] not in ("policy_finance_settlement", "policy_us_returns_v0", "policy_us_returns_2027")

    # 部门/角色合取测试：fin_mgr 密级是 2，但 SOP 的 allowed_roles 不含 finance_mgr，因此 SOP 对财务同样不可见
    fin_sop = store.bm25.search("SOP 内部 接待 规范", fin, top_k=20)
    assert "sop_internal_service" not in {c.doc_id for c in fin_sop}
    # 正向对照：财务能查到本部门 L2 结算底价，证明过滤不是一刀切返回空
    fin_base = store.bm25.search("结算 底价 渠道 成本", fin, top_k=20)
    assert "policy_finance_settlement" in {c.doc_id for c in fin_base}


def test_site_prefilter_and_sop_not_returned_for_customer_questions(store_and_rs, access_factory):
    _, rs = store_and_rs
    alice = access_factory()
    res = rs.search("退货窗口多少天 退款规则", access=alice, site="US", doc_types=["policy", "ingredient", "faq"], top_k=20, top_n=8)
    assert len(res) > 0
    for c in res:
        assert c.site in ("US", "ALL")
        assert c.doc_type in ("policy", "ingredient", "faq")
