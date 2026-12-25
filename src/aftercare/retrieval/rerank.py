"""重排接口与实现（默认 Noop 透传 RRF 顺序；本地 CrossEncoder 为可选免 key 模型）。"""
import logging

from aftercare.schemas.retrieval import RetrievedChunk

logger = logging.getLogger(__name__)


class NoopReranker:
    name = "noop"

    def rerank(self, query: str, chunks: list[RetrievedChunk], top_n: int) -> list[RetrievedChunk]:
        out = list(chunks[:top_n])
        for c in out:
            c.rerank_score = c.rrf_score
        return out


class LocalCrossEncoderReranker:
    """本地免费 CrossEncoder 重排模型（需本地已安装 sentence-transformers 并下载权重）。"""

    name = "cross_encoder"

    def __init__(self, model_name: str = "BAAI/bge-reranker-base"):
        self.model_name = model_name
        self._model = None

    def _get_model(self):
        if self._model is None:
            from sentence_transformers import CrossEncoder
            self._model = CrossEncoder(self.model_name)
        return self._model

    def rerank(self, query: str, chunks: list[RetrievedChunk], top_n: int) -> list[RetrievedChunk]:
        if not chunks:
            return []
        try:
            model = self._get_model()
            pairs = [[query, c.text] for c in chunks]
            scores = model.predict(pairs)
            ranked = sorted(zip(chunks, scores), key=lambda x: float(x[1]), reverse=True)
            out = []
            for c, sc in ranked[:top_n]:
                c.rerank_score = float(sc)
                out.append(c)
            return out
        except Exception as e:
            logger.warning("CrossEncoder 重排加载/推理失败，降级为 RRF 直通：%s", e)
            return NoopReranker().rerank(query, chunks, top_n)
