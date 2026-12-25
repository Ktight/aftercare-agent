"""Embedding 向量提供方接口与实现（本地免费 ONNX 模型 / 本地 sentence-transformers / 哈希测试桩 / 远程 API）。

默认策略（响应「embedding 优先用免费模型」）：
- local（默认）：本地免费 bge-small-zh-v1.5，优先用 ONNX Runtime 轻量推理（约 24MB 量化权重，CPU 即可跑，免下载 2.5GB PyTorch）；
  若显式设置 LOCAL_EMBEDDING_BACKEND=sentence_transformers 则走 sentence-transformers 原生加载。
- mock_hash：确定性哈希伪向量桩，仅供无网络单测与 CI 跑通管道，不具备语义相似度，严禁作为正式检索效果指标。
- remote_api：OpenAI 兼容 /embeddings 接口（如阿里云百炼 text-embedding-v3，需单独向量 key 或额度）。
"""
import hashlib
import json
import math
import re
import urllib.request
from pathlib import Path
from typing import Protocol

from aftercare.infra.settings import PROJECT_ROOT, Settings, get_settings


class EmbeddingProvider(Protocol):
    dimension: int
    provider_name: str

    def embed(self, texts: list[str]) -> list[list[float]]:
        ...


class HashEmbeddingProvider:
    """确定性哈希伪向量桩：仅用于无 key 跑通入库与管道测试，不具备语义相似度，严禁用于检索效果指标。"""

    def __init__(self, dimension: int = 256):
        self.dimension = dimension
        self.provider_name = f"mock_hash({dimension}d, test-stub-only)"

    def embed(self, texts: list[str]) -> list[list[float]]:
        out = []
        for t in texts:
            vec = [0.0] * self.dimension
            tokens = re.findall(r"[\w]+|[一-鿿]", t.lower())
            cn_chars = [c for c in t if "一" <= c <= "鿿"]
            bigrams = [cn_chars[i] + cn_chars[i + 1] for i in range(len(cn_chars) - 1)]
            for tok in tokens + bigrams:
                h = int(hashlib.sha256(tok.encode("utf-8")).hexdigest()[:8], 16)
                idx = h % self.dimension
                sign = 1.0 if (h >> 31) & 1 else -1.0
                vec[idx] += sign * 1.0
            norm = math.sqrt(sum(x * x for x in vec)) or 1.0
            out.append([round(x / norm, 6) for x in vec])
        return out


DEFAULT_ONNX_FILES = {
    "onnx/model_quantized.onnx": "https://modelscope.cn/models/Xenova/bge-small-zh-v1.5/resolve/master/onnx/model_quantized.onnx",
    "tokenizer.json": "https://modelscope.cn/models/Xenova/bge-small-zh-v1.5/resolve/master/tokenizer.json",
    "config.json": "https://modelscope.cn/models/Xenova/bge-small-zh-v1.5/resolve/master/config.json",
}


def ensure_onnx_model_files(model_dir: Path, repo_files: dict[str, str] | None = None) -> None:
    """确保本地 ONNX 模型文件齐全；缺失时从国内魔搭（ModelScope）公开仓库下载（免 key，不进代码库）。"""
    repo_files = repo_files or DEFAULT_ONNX_FILES
    for rel, url in repo_files.items():
        dest = model_dir / rel
        if dest.exists() and dest.stat().st_size > 0:
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        print(f"[embedding] 首次使用，正在下载免费本地向量模型文件 {rel}（魔搭公开源）...", flush=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=60) as resp, open(tmp, "wb") as f:
            while True:
                chunk = resp.read(1024 * 512)
                if not chunk:
                    break
                f.write(chunk)
        tmp.replace(dest)


class LocalOnnxEmbedding:
    """本地免费 ONNX 向量模型（Xenova/bge-small-zh-v1.5 int8 量化导出，512 维，均值池化 + L2 归一化）。

    特点：无需 GPU、无需 PyTorch（避免拉取数 GB 的 CUDA 依赖）、免 API key、数据不出本机。
    """

    def __init__(self, model_dir: str | Path | None = None, max_length: int = 512, auto_download: bool = True):
        self.model_dir = Path(model_dir) if model_dir else (PROJECT_ROOT / "data" / "models" / "bge-small-zh-v1.5-onnx")
        self.max_length = max_length
        self.auto_download = auto_download
        self.dimension = 512
        self.provider_name = "local:onnx-bge-small-zh-v1.5-int8(512d,free-local)"
        self._session = None
        self._tokenizer = None
        self._input_names: set[str] = set()

    def _ensure_model(self):
        if self._session is not None:
            return
        try:
            import onnxruntime as ort
            from tokenizers import Tokenizer
        except ImportError as e:
            raise RuntimeError("本地 ONNX 向量模式需要安装 onnxruntime 与 tokenizers<1.0（见 requirements.txt）。") from e
        model_path = self.model_dir / "onnx" / "model_quantized.onnx"
        tok_path = self.model_dir / "tokenizer.json"
        if not model_path.exists() or not tok_path.exists():
            if not self.auto_download:
                raise RuntimeError(f"本地 ONNX 模型文件缺失：{self.model_dir}（请先下载模型文件）")
            ensure_onnx_model_files(self.model_dir)
        self._tokenizer = Tokenizer.from_file(str(tok_path))
        self._tokenizer.enable_truncation(max_length=self.max_length)
        self._session = ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])
        self._input_names = {i.name for i in self._session.get_inputs()}

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        self._ensure_model()
        import numpy as np

        assert self._tokenizer is not None and self._session is not None
        enc = self._tokenizer.encode_batch(texts)
        maxlen = max(len(e.ids) for e in enc)
        pad_id = self._tokenizer.token_to_id("[PAD]") or 0
        input_ids = np.full((len(enc), maxlen), pad_id, dtype=np.int64)
        attn = np.zeros((len(enc), maxlen), dtype=np.int64)
        for i, e in enumerate(enc):
            input_ids[i, : len(e.ids)] = e.ids
            attn[i, : len(e.ids)] = 1

        feeds: dict = {"input_ids": input_ids, "attention_mask": attn}
        if "token_type_ids" in self._input_names:
            feeds["token_type_ids"] = np.zeros_like(input_ids)
        hidden = self._session.run(None, feeds)[0]
        mask = attn[..., None].astype(np.float32)
        pooled = (hidden * mask).sum(axis=1) / np.clip(mask.sum(axis=1), 1e-9, None)
        norms = np.linalg.norm(pooled, axis=1, keepdims=True)
        normed = pooled / np.clip(norms, 1e-12, None)
        self.dimension = int(normed.shape[1])
        return [[float(x) for x in row] for row in normed]


class LocalSentenceTransformerEmbedding:
    """本地开源向量模型（sentence-transformers 原生加载，如 BAAI/bge-small-zh-v1.5），免 API key。"""

    def __init__(self, model_name: str = "BAAI/bge-small-zh-v1.5", dimension: int | None = None):
        self.model_name = model_name
        self.provider_name = f"local:sentence-transformers:{model_name}"
        self._model = None
        self.dimension = dimension or 0

    def _ensure_model(self):
        if self._model is None:
            try:
                from sentence_transformers import SentenceTransformer
            except ImportError as e:
                raise RuntimeError(
                    "未安装 sentence-transformers。请使用默认 EMBEDDING_PROVIDER=local（ONNX 轻量后端），"
                    "或在隔离环境额外安装 sentence-transformers。"
                ) from e
            self._model = SentenceTransformer(self.model_name)
            self.dimension = int(self._model.get_sentence_embedding_dimension())
        return self._model

    def embed(self, texts: list[str]) -> list[list[float]]:
        m = self._ensure_model()
        vecs = m.encode(texts, normalize_embeddings=True)
        self.dimension = len(vecs[0])
        return [[float(x) for x in row] for row in vecs]


class RemoteAPIEmbedding:
    """OpenAI 兼容 /embeddings 接口（标准库 urllib 实现，仅使用环境变量 key）。"""

    def __init__(self, base_url: str, api_key: str, model: str, dimension: int | None = None):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.provider_name = f"remote:{model}"
        self.dimension = dimension or 0

    def embed(self, texts: list[str]) -> list[list[float]]:
        url = f"{self.base_url}/embeddings"
        body = json.dumps({"model": self.model, "input": texts}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        vectors = [item["embedding"] for item in data["data"]]
        self.dimension = len(vectors[0])
        return vectors


def get_embedding_provider(settings: Settings | None = None) -> EmbeddingProvider:
    settings = settings or get_settings()
    mode = settings.embedding_provider.lower()
    if mode == "local":
        backend = settings.local_embedding_backend.lower()
        if backend == "sentence_transformers":
            dim = None if settings.embedding_dimension in (256, 512) else settings.embedding_dimension
            return LocalSentenceTransformerEmbedding(settings.local_embedding_model, dim)
        return LocalOnnxEmbedding(auto_download=True)
    if mode == "remote_api":
        base = settings.embedding_base_url or settings.llm_base_url
        key = settings.embedding_api_key or settings.llm_api_key
        if not key or not settings.embedding_model:
            raise RuntimeError("remote_api 向量模式需要在环境变量配置 EMBEDDING_MODEL 与 API Key")
        return RemoteAPIEmbedding(base, key, settings.embedding_model, settings.embedding_dimension)
    return HashEmbeddingProvider(settings.embedding_dimension or 256)


def cosine_similarity(v1: list[float], v2: list[float]) -> float:
    if len(v1) != len(v2):
        raise ValueError(f"向量维度不一致（{len(v1)} vs {len(v2)}）：请确认是否切换了 Embedding 模型却未重建索引")
    dot = sum(a * b for a, b in zip(v1, v2))
    n1 = math.sqrt(sum(a * a for a in v1)) or 1.0
    n2 = math.sqrt(sum(b * b for b in v2)) or 1.0
    return dot / (n1 * n2)
