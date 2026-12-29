"""LangGraph 编译装配（13 个物理节点含预置 ToolNode）。"""
import sqlite3
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode

from aftercare.graph.edges import after_agent_tools, after_approval, after_grade, after_parse, after_verify
from aftercare.graph.nodes import (
    agent_tools,
    approval_gate,
    clarify,
    ensure_order_facts,
    execute_action,
    finalize,
    generate,
    grade_evidence,
    make_tools_node,
    parse_request,
    retrieve,
    rewrite_query,
    verify,
)
from aftercare.graph.state import AgentState
from aftercare.tools.registry import MODEL_TOOLS


def build_checkpointer(checkpoint_db_path: str | Path | None = None, postgres_dsn: str | None = None):
    """创建 Checkpointer：默认本地 SQLite 持久化；传入 postgres_dsn 时使用 PostgreSQL Checkpointer（自动建表）。"""
    if postgres_dsn:
        import psycopg
        from langgraph.checkpoint.postgres import PostgresSaver
        from psycopg.rows import dict_row

        conn = psycopg.connect(postgres_dsn, autocommit=True, prepare_threshold=0, row_factory=dict_row, connect_timeout=10)
        saver = PostgresSaver(conn)
        saver.setup()
        return saver, conn
    if checkpoint_db_path is None:
        raise ValueError("必须提供 checkpoint_db_path 或 postgres_dsn")
    path = Path(checkpoint_db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL;")
    saver = SqliteSaver(conn)
    saver.setup()
    return saver, conn


def build_graph(
    *,
    checkpointer=None,
    checkpoint_db_path: str | Path | None = None,
    postgres_dsn: str | None = None,
):
    builder = StateGraph(AgentState)
    prebuilt_tool_node = ToolNode(MODEL_TOOLS)

    builder.add_node("parse_request", parse_request)
    builder.add_node("clarify", clarify)
    builder.add_node("agent_tools", agent_tools)
    builder.add_node("tools", make_tools_node(prebuilt_tool_node))
    builder.add_node("ensure_order_facts", ensure_order_facts)
    builder.add_node("retrieve", retrieve)
    builder.add_node("grade_evidence", grade_evidence)
    builder.add_node("rewrite_query", rewrite_query)
    builder.add_node("generate", generate)
    builder.add_node("verify", verify)
    builder.add_node("approval_gate", approval_gate)
    builder.add_node("execute_action", execute_action)
    builder.add_node("finalize", finalize)

    builder.add_edge(START, "parse_request")

    builder.add_conditional_edges(
        "parse_request",
        after_parse,
        {"generate": "generate", "clarify": "clarify", "agent_tools": "agent_tools"},
    )
    builder.add_edge("clarify", "finalize")

    builder.add_conditional_edges(
        "agent_tools",
        lambda s, config: after_agent_tools(s, int((config.get("configurable", {}) if config else {}).get("max_tool_calls", 4))),
        {"tools": "tools", "ensure_order_facts": "ensure_order_facts"},
    )
    builder.add_edge("tools", "agent_tools")

    builder.add_edge("ensure_order_facts", "retrieve")
    builder.add_edge("retrieve", "grade_evidence")

    builder.add_conditional_edges(
        "grade_evidence",
        lambda s, config: after_grade(s, int((config.get("configurable", {}) if config else {}).get("max_retrieval_retry", 2))),
        {"generate": "generate", "rewrite_query": "rewrite_query"},
    )
    builder.add_edge("rewrite_query", "retrieve")

    builder.add_edge("generate", "verify")
    builder.add_conditional_edges(
        "verify",
        after_verify,
        {"generate": "generate", "finalize": "finalize", "approval_gate": "approval_gate"},
    )

    builder.add_conditional_edges(
        "approval_gate",
        after_approval,
        {"execute_action": "execute_action", "finalize": "finalize"},
    )
    builder.add_edge("execute_action", "finalize")
    builder.add_edge("finalize", END)

    keep_conn = None
    if checkpointer is None:
        checkpointer, keep_conn = build_checkpointer(checkpoint_db_path, postgres_dsn=postgres_dsn)

    try:
        compiled = builder.compile(checkpointer=checkpointer)
    except Exception:
        if keep_conn is not None:
            keep_conn.close()
        raise
    if keep_conn is not None:
        # 持有底层 SQLite/PG 连接，由 AppContainer.close() 统一释放
        compiled._aftercare_checkpoint_conn = keep_conn
    return compiled


def close_graph(graph) -> None:
    """释放 build_graph 自行创建的 Checkpointer 连接；外部注入的 Checkpointer 不接管。"""
    conn = getattr(graph, "_aftercare_checkpoint_conn", None)
    if conn is not None:
        conn.close()
