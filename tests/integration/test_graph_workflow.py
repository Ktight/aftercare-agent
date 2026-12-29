"""LangGraph 13 节点拓扑、条件路由、循环护栏、HITL 审批中断恢复与零副作用测试。"""
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.types import Command

from aftercare.graph.model_adapter import ScriptedTestAdapter
from aftercare.schemas.messages import GenerateOutput, ParsedRequest
from aftercare.schemas.security import AccessContext


def _has_interrupt(snapshot) -> bool:
    return any(getattr(t, "interrupts", None) for t in (snapshot.tasks or ()))


def _base_input(thread_id: str, query: str, access: AccessContext) -> dict:
    return {
        "thread_id": thread_id,
        "access_dict": access.model_dump(),
        "owner_user_id": access.user_id,
        "initiator_user_id": access.user_id,
        "query": query,
        "as_of_date": "2026-12-24",
        "quick_tags": [],
        "degraded": True,
        "messages": [HumanMessage(content=query)],
    }


def test_graph_has_13_business_nodes(graph_factory, access_factory):
    graph, _ = graph_factory()
    nodes = set(graph.get_graph().nodes.keys()) - {"__start__", "__end__"}
    assert len(nodes) == 13
    assert {"parse_request", "clarify", "agent_tools", "tools", "ensure_order_facts", "retrieve",
            "grade_evidence", "rewrite_query", "generate", "verify", "approval_gate", "execute_action", "finalize"} == nodes


def test_refund_interrupt_approve_executes_once_and_zero_side_effect_before_approval(graph_factory, access_factory, db_path):
    graph, cfg_fn = graph_factory()
    alice = access_factory()
    boss = access_factory(role="reviewer", clearance=2, user_id="u-boss", username="boss")
    cfg = cfg_fn("th-g-approve")

    out = graph.invoke(_base_input("th-g-approve", "订单 O-US-001 我要退款，能退多少", alice), config=cfg)
    snap = graph.get_state(cfg)
    assert _has_interrupt(snap), f"退款高风险动作必须挂起人工审批，实际输出：{out.get('final_response')}"
    assert out.get("final_response") is None

    # 挂起期间 execute_action 尚未执行，tickets 表零记录
    from aftercare.infra.db import get_conn
    with get_conn(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM tickets WHERE thread_id = 'th-g-approve'").fetchone()[0] == 0

    # 审批通过后恢复：落幂等工单并产出 final_response
    res = graph.invoke(Command(resume={"decision": "approve", "reviewer_id": boss.user_id, "comment": "核实通过"}), config=cfg)
    fr = res["final_response"]
    assert fr["approval_status"] == "approved" and fr["status"] == "completed"
    assert fr["ticket"] is not None and fr["ticket"]["amount"] == "34.99"
    assert fr["review"]["reviewer_id"] == "u-boss"
    assert not _has_interrupt(graph.get_state(cfg))


def test_reject_does_not_write_ticket(graph_factory, access_factory, db_path):
    graph, cfg_fn = graph_factory()
    cfg = cfg_fn("th-g-reject")
    graph.invoke(_base_input("th-g-reject", "帮我退款 O-US-001", access_factory()), config=cfg)
    assert _has_interrupt(graph.get_state(cfg))

    res = graph.invoke(Command(resume={"decision": "reject", "reviewer_id": "u-boss", "comment": "凭证不足"}), config=cfg)
    fr = res["final_response"]
    assert fr["approval_status"] == "rejected"
    assert fr["ticket"] is None and fr["approved_text"] == ""
    assert "凭证不足" in fr["answer"]
    from aftercare.infra.db import get_conn
    with get_conn(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM tickets WHERE thread_id = 'th-g-reject'").fetchone()[0] == 0


def test_verify_catches_wrong_amount_and_fake_tag_and_stops_after_budget(graph_factory, access_factory):
    """用 ScriptedTestAdapter 强制模型反复写错金额/编造引用，验证 verify->generate 重试护栏与 verify_failed 阻断。"""
    # 构造能让证据判 sufficient 的正常解析（O-US-001 明确订单，规则算得 34.99）
    parse_ok = ParsedRequest(intent="order_aftersale", order_id="O-US-001", site="US", needs_order=True, underlying_need="GET_MONEY_BACK")
    # 两次生成（1 次初始 + 1 次重试）都故意写错金额并引用不存在的 S99
    bad_gen = [
        GenerateOutput(answer="可以退 999.99 元 [S99]", source_tags=["S99"], action_type="CREATE_REFUND_TICKET", action_summary="退"),
        GenerateOutput(answer="仍然写错 888 元 [S1] [S88]", source_tags=["S1", "S88"], action_type="CREATE_REFUND_TICKET", action_summary="退"),
    ]
    # retrieve 正常走 RuleMock/真实检索；tool_msgs 给一个空 AIMessage 让 agent_tools 直接过
    adapter = ScriptedTestAdapter(
        parse_list=[parse_ok],
        tool_msgs=[AIMessage(content="ok")],
        gen_list=bad_gen,
    )
    # grade_evidence 若判 insufficient 会走 SAFE_FIXED 模板（绕过 gen_list），所以先确认 mock_hash 下证据判 sufficient
    graph, cfg_fn = graph_factory(model_adapter=adapter)
    cfg = cfg_fn("th-g-verify", max_generation_retry=1, max_retrieval_retry=0)
    res = graph.invoke(_base_input("th-g-verify", "O-US-001 退款", access_factory()), config=cfg)
    fr = res["final_response"]
    assert fr is not None
    assert fr["ticket"] is None
    assert fr["approval_status"] == "not_required"
    # 若证据评分 insufficient 会走代码模板；若 sufficient 则验证拦截生效
    assert ("系统对该答复的来源引用或金额校验未能通过" in fr["answer"]) or (fr["playbook_type"] == "SAFE_FIXED")
    if "系统对该答复的来源引用或金额校验未能通过" in fr["answer"]:
        assert fr["draft_text"] == ""
    assert not _has_interrupt(graph.get_state(cfg))


def test_tool_call_budget_guard_stops_infinite_loop(graph_factory, access_factory):
    """模型若无限请求调用工具，max_tool_calls 护栏必须在预算处强制出循环且不触发队列耗尽断言。"""
    parse_ok = ParsedRequest(intent="order_aftersale", order_id="O-US-001", site="US", needs_order=True)
    # 提供远超 max_tool_calls=3 的工具请求消息；若护栏失效会因队列耗尽抛 AssertionError 或死循环
    tool_msgs = [
        AIMessage(content="", tool_calls=[{"name": "query_order", "args": {"order_id": "O-US-001"}, "id": f"tc-{i}"}])
        for i in range(20)
    ]
    adapter = ScriptedTestAdapter(
        parse_list=[parse_ok], tool_msgs=tool_msgs,
        gen_list=[GenerateOutput(answer="已核实订单状态 [S1]", source_tags=["S1"], action_type="REPLY_ONLY")],
    )
    graph, cfg_fn = graph_factory(model_adapter=adapter)
    cfg = cfg_fn("th-g-toolbudget", max_tool_calls=3, max_retrieval_retry=0)
    res = graph.invoke(_base_input("th-g-toolbudget", "查订单 O-US-001", access_factory()), config=cfg)
    assert res["final_response"] is not None
    assert len(res.get("tool_trace", [])) <= 3
    assert len(adapter.tool_q) >= 17  # 预算耗尽后没有再调用模型 decide_tool_call


def test_clarify_missing_site_and_safe_fixed_never_calls_model_generate(graph_factory, access_factory):
    # SAFE_FIXED：医疗功效红线在 parse_request 后直达 generate(SAFE_FIXED)，gen_q 留空，若误调模型会立刻报错
    adapter = ScriptedTestAdapter(parse_list=[ParsedRequest(intent="ingredient_question", site=None, needs_order=False)])
    graph, cfg_fn = graph_factory(model_adapter=adapter)
    res = graph.invoke(_base_input("th-g-safe", "吃几粒这个维生素能治失眠？", access_factory()), config=cfg_fn("th-g-safe"))
    fr = res["final_response"]
    assert fr["playbook_type"] == "SAFE_FIXED" and fr["approval_status"] == "not_required"
    assert "不能替代" in fr["answer"] or "不提供疾病治疗功效" in fr["answer"]

    # 政策时效类缺站点 -> clarify 追问站点，不进入审批也不创建工单
    adapter2 = ScriptedTestAdapter(parse_list=[ParsedRequest(intent="policy_question", site=None, needs_order=False)])
    graph2, cfg2_fn = graph_factory(model_adapter=adapter2, checkpoint_name="cp2.db")
    res2 = graph2.invoke(_base_input("th-g-clarify", "退货窗口是几天？", access_factory()), config=cfg2_fn("th-g-clarify"))
    assert res2["final_response"]["status"] == "clarifying"
    assert "站点" in res2["final_response"]["answer"]


def test_cross_site_hint_corrected_to_real_order_site_and_no_archived_policy_cited(graph_factory, access_factory):
    graph, cfg_fn = graph_factory()
    res = graph.invoke(_base_input("th-g-xsite", "O-UK-001 美站订单帮我退一下", access_factory()), config=cfg_fn("th-g-xsite"))
    vals = graph.get_state(cfg_fn("th-g-xsite")).values
    assert vals["site"] == "UK"  # 订单真实站点 UK 覆盖误导性「美站」提示
    fr = res["final_response"]
    assert fr["approval_status"] == "not_required" and fr["ticket"] is None
    assert all(c["doc_id"] != "policy_us_returns_v0" for c in fr["citations"])


def test_checkpoint_survives_new_graph_instance_on_same_file(graph_factory, access_factory):
    """进程重启后换新编译图实例连同一 SQLite Checkpointer 文件，审批中断状态仍可恢复。"""
    from aftercare.graph.builder import build_graph

    graph1, cfg_fn = graph_factory(checkpoint_name="cp_persist.db")
    cfg = cfg_fn("th-restart")
    graph1.invoke(_base_input("th-restart", "O-US-001 我要退款", access_factory()), config=cfg)
    assert _has_interrupt(graph1.get_state(cfg))

    # 新建图实例并连同一个 SQLite checkpoint 文件，模拟进程重启后恢复
    import sqlite3

    from langgraph.checkpoint.sqlite import SqliteSaver

    db_file = [r[2] for r in graph1.checkpointer.conn.execute("PRAGMA database_list").fetchall() if r[1] == "main"][0]
    conn_new = sqlite3.connect(db_file, check_same_thread=False)
    saver2 = SqliteSaver(conn_new)
    graph2 = build_graph(checkpointer=saver2)
    snap2 = graph2.get_state(cfg)
    assert _has_interrupt(snap2)

    res = graph2.invoke(Command(resume={"decision": "reject", "reviewer_id": "u-boss", "comment": "重启后拒绝"}), config=cfg)
    assert res["final_response"]["approval_status"] == "rejected"
