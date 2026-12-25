"""检索层消融评测 Runner（ACL 权限在所有配置中强制开启；禁止硬编码豁免 case）。"""
from typing import Any

from aftercare.eval.metrics import hit_rate_at_k, mrr_at_k, recall_at_k
from aftercare.retrieval.service import RetrievalService, rrf_fuse
from aftercare.schemas.security import AccessContext


def _dense_only(rs: RetrievalService, query: str, access: AccessContext, site, as_of_date, top_k: int, use_site_filter: bool, doc_types=None):
    qv = rs.embedder.embed([query])[0]
    return rs.store.dense_search(qv, access, top_k=top_k, site=site, as_of_date=as_of_date, doc_types=doc_types, use_site_filter=use_site_filter)


def _bm25_only(rs: RetrievalService, query: str, access: AccessContext, site, as_of_date, top_k: int, use_site_filter: bool, doc_types=None):
    return rs.store.bm25.search(query, access, top_k=top_k, site=site, as_of_date=as_of_date, doc_types=doc_types, use_site_filter=use_site_filter)


def run_retrieval_evaluation(
    rs: RetrievalService,
    cases: list[dict],
    access: AccessContext,
    as_of_date: str,
    k: int = 5,
    top_k_pool: int = 20,
) -> dict[str, Any]:
    configs = [
        ("仅稠密向量（无站点过滤，保留 ACL）", "dense", False, False),
        ("仅 BM25（无站点过滤，保留 ACL）", "bm25", False, False),
        ("混合 RRF（无站点过滤，保留 ACL）", "rrf", False, False),
        ("混合 RRF + 站点过滤 + 重排（正式配置）", "rrf", True, True),
    ]

    summary_rows = []
    per_case_failures = {}

    def _access_for_case(case: dict) -> AccessContext:
        # 检索指标在「具备该类文档访问权限的身份」下评测；权限隔离零泄漏由专门 ACL 测试验证
        cat = case.get("category")
        if cat == "restricted_acl":
            return AccessContext(user_id="eval-fin", username="fin_mgr", role="finance_mgr", dept="finance", clearance=2)
        return AccessContext(user_id="eval-boss", username="boss", role="reviewer", dept="service", clearance=2)

    for label, mode, use_site, use_rerank in configs:
        recalls, hits, mrrs = [], [], []
        cross_site_leak_total = 0
        cross_site_items_total = 0
        fails = []

        for case in cases:
            access = _access_for_case(case)
            q = case["query"]
            c_site = case.get("site")
            doc_types = case.get("doc_types")
            as_of = case.get("as_of_date") or as_of_date
            rel = case["relevant_chunk_ids"]

            if mode == "dense":
                res = _dense_only(rs, q, access, c_site, as_of, top_k_pool, use_site, doc_types)
            elif mode == "bm25":
                res = _bm25_only(rs, q, access, c_site, as_of, top_k_pool, use_site, doc_types)
            else:
                d = _dense_only(rs, q, access, c_site, as_of, top_k_pool, use_site, doc_types)
                b = _bm25_only(rs, q, access, c_site, as_of, top_k_pool, use_site, doc_types)
                rrf = rrf_fuse(d, b)
                if use_rerank:
                    res = rs.reranker.rerank(q, rrf[: max(k * 3, 12)], k) if use_rerank else rrf[:k]
                else:
                    res = rrf[:k]

            ids = [c.chunk_id for c in res]
            r_val = recall_at_k(ids, rel, k)
            h_val = hit_rate_at_k(ids, rel, k)
            m_val = mrr_at_k(ids, rel, k)
            recalls.append(r_val)
            hits.append(h_val)
            mrrs.append(m_val)

            # 跨站点混入统计（仅对指定了站点的查询）：统计前 k 个结果里的站点违规比例
            if c_site:
                topk_items = res[:k]
                bad = sum(1 for c in topk_items if c.site not in (c_site, "ALL"))
                cross_site_leak_total += bad
                cross_site_items_total += len(topk_items)

            if h_val == 0.0:
                fails.append({
                    "case_id": case.get("case_id"),
                    "query": q,
                    "expected": rel,
                    "got_top3": [(c.chunk_id, c.section_path) for c in res[:3]],
                })

        n = len(cases) or 1
        summary_rows.append({
            "config": label,
            "recall_at_k": round(sum(recalls) / n, 4),
            "hit_rate_at_k": round(sum(hits) / n, 4),
            "mrr_at_k": round(sum(mrrs) / n, 4),
            "cross_site_leak_rate": round(cross_site_leak_total / cross_site_items_total, 4) if cross_site_items_total else 0.0,
            "cases_count": len(cases),
        })
        per_case_failures[label] = fails

    return {"summary": summary_rows, "failures": per_case_failures}


def render_retrieval_report(result: dict, embedder_name: str, as_of_date: str, vector_backend_name: str = "") -> str:
    lines = [
        "# 检索层消融评测报告",
        "",
        f"- 评测时间基准日期 `as_of_date`：{as_of_date}",
        f"- Embedding 提供方：`{embedder_name}`",
    ]
    if vector_backend_name:
        lines.append(f"- 稠密向量索引后端：`{vector_backend_name}`（BM25 稀疏召回在统一关系库元数据上构建，RRF 融合后输出）")
    lines.append("- 注意：所有配置均强制开启 ACL 权限过滤；开关仅作用于「站点过滤」与「检索融合/重排」。")
    if "mock_hash" in embedder_name:
        lines.append("- **特别说明**：当前向量使用 `mock_hash` 测试桩（非语义向量模型），仅验证检索与过滤管道连通性；正式语义检索指标请设置 `EMBEDDING_PROVIDER=local`（免费本地 bge 模型）或确认后的向量服务后重跑本报告。")
    lines.append("- **样本规模说明**：本报告基于仓库内置合成语料与标注用例实测生成，可用 `python -m aftercare.cli.run_eval` 一键复算；样本规模较小，指标反映当前测试集表现，不直接等同于生产大规模语料指标。")
    lines.extend([
        "",
        "| 检索配置 | Recall@5 | HitRate@5 | MRR@5 | 跨站点混入率 | 样本数 |",
        "| --- | --- | --- | --- | --- | --- |",
    ])
    for r in result["summary"]:
        lines.append(f"| {r['config']} | {r['recall_at_k']:.4f} | {r['hit_rate_at_k']:.4f} | {r['mrr_at_k']:.4f} | {r['cross_site_leak_rate']:.2%} | {r['cases_count']} |")
    lines.append("")
    return "\n".join(lines)
