"""检索评测指标纯函数（公式清晰，附单测手算校验）。"""


def recall_at_k(retrieved_ids: list[str], relevant_ids: list[str], k: int) -> float:
    rel = set(relevant_ids)
    if not rel:
        return 0.0
    top = set(retrieved_ids[:k])
    return len(top & rel) / len(rel)


def hit_rate_at_k(retrieved_ids: list[str], relevant_ids: list[str], k: int) -> float:
    top = set(retrieved_ids[:k])
    return 1.0 if any(r in top for r in relevant_ids) else 0.0


def mrr_at_k(retrieved_ids: list[str], relevant_ids: list[str], k: int) -> float:
    rel = set(relevant_ids)
    for rank, rid in enumerate(retrieved_ids[:k], start=1):
        if rid in rel:
            return 1.0 / rank
    return 0.0
