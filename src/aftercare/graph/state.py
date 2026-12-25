"""LangGraph State 定义（所有字段均可 JSON/msgpack 持久化，reducer 语义显式声明）。"""
import operator
from typing import Annotated, Any, TypedDict

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages


class AgentState(TypedDict, total=False):
    # 消息历史：追加合并（add_messages），不覆盖
    messages: Annotated[list[BaseMessage], add_messages]

    # 会话与身份上下文（普通基础类型，方便 checkpoint 序列化）
    thread_id: str
    access_dict: dict[str, Any]
    owner_user_id: str
    initiator_user_id: str
    query: str
    as_of_date: str
    quick_tags: list[str]

    # 解析与要素
    intent: str
    order_id: str | None
    site: str | None
    needs_order: bool
    underlying_need: str
    missing_slots: list[str]
    content_guard: dict[str, Any]

    # 工具与事实
    order_facts: dict[str, Any] | None
    product_info: dict[str, Any] | None
    refund_calc: dict[str, Any] | None
    tool_trace: Annotated[list[dict[str, Any]], operator.add]

    # 检索与证据
    candidate_chunks: list[dict[str, Any]]  # 默认覆盖：每轮重检索替换旧候选
    tag_to_chunk: dict[str, str]
    retrieval_retry_count: int
    rewrite_query_text: str
    evidence_score: float
    evidence_verdict: str

    # 策略与生成校验
    playbook_type: str
    draft: dict[str, Any] | None
    generation_retry_count: int
    verify_errors: list[str]
    verify_failed: bool

    # 风险与审批
    risk_level: str
    approval_status: str
    reviewer_id: str | None
    review_comment: str
    approved_amount: str
    approved_text: str

    # 输出与观测
    ticket_result: dict[str, Any] | None
    final_response: dict[str, Any] | None
    trace: Annotated[list[dict[str, Any]], operator.add]
    total_tokens: int
    long_term_memories: list[dict[str, Any]]  # 跨会话长期记忆（仅历史参考，不覆盖实时事实）
    degraded: bool
