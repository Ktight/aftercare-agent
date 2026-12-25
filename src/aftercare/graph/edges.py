"""条件边路由函数（纯函数：只读 state 返回分支名，零网络/DB 副作用）。"""


def after_parse(state: dict) -> str:
    if state.get("content_guard", {}).get("blocked"):
        return "generate"
    if state.get("missing_slots"):
        return "clarify"
    return "agent_tools"


def after_agent_tools(state: dict, max_tool_calls: int = 4) -> str:
    msgs = state.get("messages", [])
    if not msgs:
        return "ensure_order_facts"
    last = msgs[-1]
    tool_calls = getattr(last, "tool_calls", None) or []
    used = len(state.get("tool_trace", []))
    if tool_calls and used < max_tool_calls:
        return "tools"
    return "ensure_order_facts"


def after_grade(state: dict, max_retrieval_retry: int = 2) -> str:
    if state.get("evidence_verdict") == "sufficient":
        return "generate"
    if int(state.get("retrieval_retry_count", 0)) < max_retrieval_retry:
        return "rewrite_query"
    return "generate"


def after_verify(state: dict) -> str:
    if state.get("verify_failed"):
        return "finalize"
    if state.get("verify_errors"):
        return "generate"
    draft = state.get("draft") or {}
    if draft.get("action_type") == "REPLY_ONLY":
        return "finalize"
    return "approval_gate"


def after_approval(state: dict) -> str:
    if state.get("approval_status") == "approved":
        return "execute_action"
    return "finalize"
