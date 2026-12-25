"""命令行评测入口：运行检索层 4 组消融评测并落盘报告。"""
import argparse
import json
from pathlib import Path

from aftercare.eval.runner import render_retrieval_report, run_retrieval_evaluation
from aftercare.infra.db import db_file_path
from aftercare.infra.settings import PROJECT_ROOT, get_settings
from aftercare.retrieval.embeddings import get_embedding_provider
from aftercare.retrieval.rerank import LocalCrossEncoderReranker, NoopReranker
from aftercare.retrieval.service import RetrievalService
from aftercare.retrieval.store import VectorStore
from aftercare.schemas.security import AccessContext


def main():
    parser = argparse.ArgumentParser(description="运行检索层消融评测")
    parser.add_argument("--out", default=str(PROJECT_ROOT / "reports" / "retrieval_eval.md"), help="Markdown 报告输出路径")
    args = parser.parse_args()

    settings = get_settings()
    db_path = str(db_file_path())
    embedder = get_embedding_provider(settings)
    reranker = LocalCrossEncoderReranker(settings.local_rerank_model) if settings.rerank_provider == "cross_encoder" else NoopReranker()
    store = VectorStore(db_path)
    rs = RetrievalService(store, embedder, reranker)

    cases_path = PROJECT_ROOT / "data" / "eval" / "retrieval_cases.json"
    cases = json.loads(cases_path.read_text(encoding="utf-8"))
    eval_access = AccessContext(user_id="eval-boss", username="boss", role="reviewer", dept="service", clearance=2)

    result = run_retrieval_evaluation(rs, cases, eval_access, settings.as_of_date, k=5)
    md = render_retrieval_report(result, embedder.provider_name, settings.as_of_date, vector_backend_name=store.backend)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(md, encoding="utf-8")

    print(md)
    print(f"报告已写入: {out_path}")


if __name__ == "__main__":
    main()
