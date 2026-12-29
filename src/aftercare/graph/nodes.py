"""LangGraph 13 个节点实现（同步函数，依赖通过 config['configurable'] 注入）。"""
import logging
import re
import time
from typing import Any

from langchain_core.messages import AIMessage
from langgraph.types import interrupt

from aftercare.graph.prompts import PROMPT_VERSION, build_safe_fixed_output
from aftercare.infra.db import get_conn, utc_now_iso
from aftercare.memory.long_term import load_user_memories, save_session_memories
from aftercare.schemas.messages import ORDER_ID_REGEX, GenerateOutput
from aftercare.schemas.security import AccessContext
from aftercare.security.content_safety import DISCLAIMER, SAFETY_RULE_VERSION, check_input_content, filter_output_text
from aftercare.security.redact import redact_for_log
from aftercare.tools.order import fetch_order_data
from aftercare.tools.refund import compute_refund
from aftercare.tools.ticket import create_aftersale_ticket

logger = logging.getLogger(__name__)


def _cfg(config) -> dict:
    return config.get("configurable", {}) if config else {}


def _trace_event(node: str, t0: float, **extra) -> dict[str, Any]:
    ev = {"node": node, "latency_ms": round((time.perf_counter() - t0) * 1000, 2), "ts": utc_now_iso()}
    ev.update(extra)
    return ev


# 1. parse_request
def parse_request(state: dict, config) -> dict:
    t0 = time.perf_counter()
    cfg = _cfg(config)
    model = cfg["model_adapter"]
    query = state.get("query", "")
    guard = check_input_content(query)
    parsed = model.parse_request(state, state.get("quick_tags", []))

    # 正则优先补准订单号（订单号格式固定）
    m = ORDER_ID_REGEX.search(query.upper())
    model_oid = (parsed.order_id or "").strip().upper()
    if not ORDER_ID_REGEX.fullmatch(model_oid):
        model_oid = None
    order_id = m.group(0) if m else model_oid

    # 多轮继承：若本轮未提新订单号，从最近历史 HumanMessage 找最近订单号
    if not order_id and parsed.needs_order:
        for msg in reversed(state.get("messages", [])):
            content = str(getattr(msg, "content", ""))
            hm = ORDER_ID_REGEX.search(content.upper())
            if hm:
                order_id = hm.group(0)
                break

    site = parsed.site
    if order_id and not site:
        seg = order_id.split("-")[1] if len(order_id.split("-")) > 1 else ""
        if seg in ("US", "EU", "UK"):
            site = seg

    needs_order = bool(parsed.needs_order or order_id)
    missing_slots: list[str] = []
    if guard.blocked:
        missing_slots = []
    else:
        if needs_order and not order_id:
            missing_slots.append("order_id")
        # 纯售后政策时效类问题要求明确站点，防跨站点套用（使用本轮解析出的 parsed.intent）
        if parsed.intent != "ingredient_question":
            is_time_policy = any(k in query for k in ("退货", "退款", "取消", "多久", "几天")) and not needs_order
            if is_time_policy and not site:
                missing_slots.append("site")

    out = {
        "intent": parsed.intent,
        "order_id": order_id,
        "site": site,
        "needs_order": needs_order,
        "underlying_need": parsed.underlying_need,
        "missing_slots": missing_slots,
        "content_guard": {"blocked": guard.blocked, "rule_id": guard.rule_id, "reason": guard.reason},
        "trace": [_trace_event("parse_request", t0, order_id=order_id, site=site, missing=missing_slots)],
    }
    return out


# 2. clarify
def clarify(state: dict, config) -> dict:
    t0 = time.perf_counter()
    missing = state.get("missing_slots", [])
    parts = []
    if "order_id" in missing:
        parts.append("请问您要查询的是哪个订单号？请提供形如 O-US-001 的订单号。")
    if "site" in missing:
        parts.append("请问这笔订单属于哪个站点（US 美站 / EU 欧洲站 / UK 英站）？不同站点的退货规则不同，需要按对应站点政策为您核对。")
    answer = " ".join(parts) or "请补充订单信息以便为您查询。"
    draft = GenerateOutput(answer=answer, source_tags=[], action_type="REPLY_ONLY", action_summary="追问缺失要素").model_dump()
    return {
        "draft": draft,
        "playbook_type": "DIRECT_CLEAR",
        "approval_status": "not_required",
        "trace": [_trace_event("clarify", t0, missing=missing)],
    }


# 3. agent_tools（模型决定是否调用只读工具）
def agent_tools(state: dict, config) -> dict:
    t0 = time.perf_counter()
    cfg = _cfg(config)
    max_calls = cfg.get("max_tool_calls", 4)
    tool_trace = state.get("tool_trace", [])
    if len(tool_trace) >= max_calls:
        # 达到工具调用预算上限，直接返回不带 tool_calls 的消息出循环
        return {
            "messages": [AIMessage(content="已达到本次工具查询预算上限，使用已获取事实继续处理。")],
            "trace": [_trace_event("agent_tools", t0, budget_reached=True)],
        }
    model = cfg["model_adapter"]
    msgs = list(state.get("messages", []))
    ai_msg = model.decide_tool_call(msgs)
    return {
        "messages": [ai_msg],
        "trace": [_trace_event("agent_tools", t0, tool_calls=len(getattr(ai_msg, "tool_calls", []) or []))],
    }


# 4. tools（预置 ToolNode 执行包装 + trace 记录与异常隔离）
def make_tools_node(tool_node):
    def tools_node(state: dict, config) -> dict:
        t0 = time.perf_counter()
        last_ai = state.get("messages", [])[-1]
        calls = getattr(last_ai, "tool_calls", []) or []
        try:
            res = tool_node.invoke(state, config)
        except Exception as e:
            # 工具层系统异常不使图崩溃：记录 trace 并写入一条错误 ToolMessage
            from langchain_core.messages import ToolMessage
            tm = [ToolMessage(content=f"工具执行异常：{type(e).__name__}，请稍后重试或转人工。", tool_call_id=c.get("id", "err")) for c in calls]
            res = {"messages": tm}
            trace_new = [{"tool": "error", "error": type(e).__name__, "args": {}} for _ in calls]
            return {"messages": res["messages"], "tool_trace": trace_new, "trace": [_trace_event("tools", t0, error=str(e))]}

        out_msgs = res.get("messages", [])
        trace_new = []
        product_info = None
        for tm in out_msgs:
            content = tm.content
            if not isinstance(content, dict):
                import json
                try:
                    content = json.loads(content)
                except Exception:
                    content = {"raw": str(content)[:200]}
            if isinstance(content, dict) and content.get("title") and content.get("sku"):
                product_info = content
            trace_new.append({"tool_message_id": getattr(tm, "tool_call_id", ""), "result_found": content.get("found") if isinstance(content, dict) else None})

        # 合并与最近一次 AIMessage 的工具名对应
        for idx, c in enumerate(calls):
            if idx < len(trace_new):
                trace_new[idx]["tool"] = c.get("name", "unknown")
                trace_new[idx]["args"] = c.get("args", {})
            else:
                trace_new[idx]["tool"] = "unknown"

        out = {
            "messages": out_msgs,
            "tool_trace": trace_new,
            "trace": [_trace_event("tools", t0, executed=len(calls))],
        }
        if product_info is not None:
            out["product_info"] = product_info
        return out

    return tools_node


# 5. ensure_order_facts（代码兜底确保订单事实与规则金额计算）
def ensure_order_facts(state: dict, config) -> dict:
    t0 = time.perf_counter()
    cfg = _cfg(config)
    db_path = cfg.get("db_path")
    as_of_date = state.get("as_of_date") or cfg.get("as_of_date", "2026-12-24")
    order_id = state.get("order_id")
    order_facts = state.get("order_facts")
    site = state.get("site")
    refund_calc = state.get("refund_calc")
    note = ""

    if state.get("needs_order") and order_id:
        # 每次都从业务库实时读取最新状态，防快照过期；若无变化且已有快照也直接复用重算
        fresh = fetch_order_data(order_id, as_of_date=as_of_date, db_path=db_path)
        order_facts = fresh
        if fresh.get("found"):
            real_site = fresh.get("site")
            if site and real_site and site != real_site:
                note = f"提问站点 {site} 与订单真实站点 {real_site} 不一致，已按订单所属 {real_site} 站政策核对。"
            site = real_site or site
            refund_calc = compute_refund(fresh, as_of_date).model_dump()
        else:
            refund_calc = compute_refund(None, as_of_date).model_dump()

    trace_ev = _trace_event("ensure_order_facts", t0, order_found=bool(order_facts and order_facts.get("found")))
    if note:
        trace_ev["note"] = note
    memories: list = []
    if cfg.get("long_term_memory_enabled", True) and state.get("owner_user_id"):
        try:
            memories = load_user_memories(
                str(state.get("owner_user_id")),
                tenant_id=(state.get("access_dict") or {}).get("tenant_id", "local"),
                limit=int(cfg.get("long_term_memory_limit", 8)),
                db_path=db_path,
            )
        except Exception:
            logger.exception("event=memory_read_failed thread_id=%s user_id=%s", state.get("thread_id"), state.get("owner_user_id"))
            memories = []

    return {
        "order_facts": order_facts,
        "site": site,
        "refund_calc": refund_calc,
        "long_term_memories": memories,
        "trace": [trace_ev],
    }


# 6. retrieve（混合检索 + RRF + 重排 + 标签映射，覆盖旧候选）
def retrieve(state: dict, config) -> dict:
    t0 = time.perf_counter()
    cfg = _cfg(config)
    retrieval = cfg["retrieval_service"]
    access = AccessContext(**state["access_dict"])
    as_of_date = state.get("as_of_date") or cfg.get("as_of_date", "2026-12-24")
    q = state.get("rewrite_query_text") or state.get("query", "")
    # 内部 SOP 是员工操作规范，不作为对外政策依据引用给顾客；仅在询问内部规范时检索
    if any(k in q for k in ("SOP", "内部规定", "接待规范", "内部培训", "红线规范")):
        doc_types = ["sop"]
    elif state.get("intent") == "ingredient_question":
        doc_types = ["ingredient", "faq"]
    else:
        doc_types = ["policy", "ingredient", "faq"]

    results = retrieval.search(
        q, access=access, site=state.get("site"), as_of_date=as_of_date,
        doc_types=doc_types, top_k=15, top_n=4,
    )
    chunk_dicts = [c.model_dump() for c in results]
    tag_to_chunk = {f"S{i + 1}": c["chunk_id"] for i, c in enumerate(chunk_dicts)}
    return {
        "candidate_chunks": chunk_dicts,
        "tag_to_chunk": tag_to_chunk,
        "trace": [_trace_event("retrieve", t0, query=q, returned=len(chunk_dicts), chunk_ids=list(tag_to_chunk.values()))],
    }


# 7. grade_evidence（可解释规则证据评分，不调 LLM）
def grade_evidence(state: dict, config) -> dict:
    t0 = time.perf_counter()
    query = state.get("rewrite_query_text") or state.get("query", "")
    chunks = state.get("candidate_chunks", [])
    if not chunks:
        score, verdict = 0.0, "insufficient"
    else:
        q_chars = set(ch for ch in query if "一" <= ch <= "鿿")
        if not q_chars:
            overlap = 1.0
        else:
            top_text = chunks[0].get("text", "")
            hit = sum(1 for ch in q_chars if ch in top_text)
            overlap = hit / len(q_chars)
        has_bm25_hit = any(c.get("bm25_score") is not None and c["bm25_score"] > 0 for c in chunks)
        if overlap >= 0.12 or has_bm25_hit:
            score = round(min(0.95, 0.55 + overlap * 0.4), 4)
            verdict = "sufficient"
        else:
            score = 0.25
            verdict = "insufficient"
    return {
        "evidence_score": score,
        "evidence_verdict": verdict,
        "trace": [_trace_event("grade_evidence", t0, score=score, verdict=verdict)],
    }


# 8. rewrite_query
def rewrite_query(state: dict, config) -> dict:
    t0 = time.perf_counter()
    model = _cfg(config)["model_adapter"]
    out = model.rewrite_query(state)
    new_count = int(state.get("retrieval_retry_count", 0)) + 1
    return {
        "rewrite_query_text": out.query,
        "retrieval_retry_count": new_count,
        "trace": [_trace_event("rewrite_query", t0, new_query=out.query, retry_count=new_count)],
    }


def select_playbook(state: dict) -> str:
    """统一优先级沟通策略路由（代码强制选择，不靠模型自选）。"""
    if (state.get("content_guard") or {}).get("blocked") or state.get("evidence_verdict") == "insufficient":
        return "SAFE_FIXED"
    q = state.get("query", "")
    if any(k in q for k in ("拆封", "破损", "特殊", "部分", "凭证", "超期", "例外")):
        return "CONDITIONAL_GUIDE"
    if state.get("underlying_need") in ("NEED_SAFETY", "NEED_SPEED"):
        return "FACT_WITH_CARE"
    return "DIRECT_CLEAR"


# 9. generate（正常模型生成或 SAFE_FIXED 代码模板）
def generate(state: dict, config) -> dict:
    t0 = time.perf_counter()
    cfg = _cfg(config)
    model = cfg["model_adapter"]
    pb = select_playbook(state)

    if pb == "SAFE_FIXED":
        # 安全红线/证据不足兜底直接由代码模板生成，不调用 LLM（保证绝不编造）
        draft = build_safe_fixed_output(state)
        retry_count = int(state.get("generation_retry_count", 0))
        if state.get("verify_errors"):
            retry_count += 1
        return {
            "playbook_type": "SAFE_FIXED",
            "draft": draft,
            "generation_retry_count": retry_count,
            "trace": [_trace_event("generate", t0, playbook="SAFE_FIXED", mode="code_template")],
        }

    chunks_by_id = {c["chunk_id"]: c for c in state.get("candidate_chunks", [])}
    tag_map = state.get("tag_to_chunk", {})
    chunks_for_prompt = [{"tag": tag, "chunk": chunks_by_id[cid]} for tag, cid in tag_map.items() if cid in chunks_by_id]

    gen_state = dict(state)
    if state.get("verify_errors"):
        # 把上次校验失败原因放进上下文辅助修正
        gen_state["verify_hint"] = "；".join(state["verify_errors"])

    draft_obj = model.generate(gen_state, chunks_for_prompt, pb)
    retry_count = int(state.get("generation_retry_count", 0))
    if state.get("verify_errors"):
        retry_count += 1
    # 代码硬约束：普通生成仍不得绕过安全底线
    if pb == "SAFE_FIXED":
        draft_obj.action_type = "REPLY_ONLY"

    return {
        "playbook_type": pb,
        "draft": draft_obj.model_dump(),
        "generation_retry_count": retry_count,
        "trace": [_trace_event("generate", t0, playbook=pb, action=draft_obj.action_type)],
    }


# 10. verify（纯代码校验引用/站点/金额/风险映射）
def verify(state: dict, config) -> dict:
    t0 = time.perf_counter()
    cfg = _cfg(config)
    max_gen_retry = cfg.get("max_generation_retry", 1)
    d = state.get("draft") or {}
    tags = list(d.get("source_tags", []) or [])
    answer = str(d.get("answer", ""))
    tag_to_chunk = state.get("tag_to_chunk", {})
    valid_tags = set(tag_to_chunk.keys())
    chunks_by_id = {c["chunk_id"]: c for c in state.get("candidate_chunks", [])}
    pb = state.get("playbook_type", "DIRECT_CLEAR")

    errors: list[str] = []
    # 非安全兜底剧本若政策/售后类问题要求提供引用（除非确实无候选）
    if pb != "SAFE_FIXED" and state.get("intent") in ("policy_question", "mixed", "order_aftersale") and chunks_by_id and not tags:
        # 订单未查到或纯事实说明可不强制引用，仅在生成政策结论且无引用时报错
        if "未查到" not in answer and "未查询到" not in answer:
            errors.append("政策或售后答复缺少来源引用标签")

    for t in tags:
        if t not in valid_tags:
            errors.append(f"引用标签 {t} 不在本轮候选来源中（疑似编造或跨轮残留）")

    found_in_text = {f"S{n}" for n in re.findall(r"\[S(\d+)\]", answer)}
    if found_in_text != set(tags):
        errors.append(f"正文引用标记 {sorted(found_in_text)} 与 source_tags {sorted(tags)} 不一致")

    site = state.get("site")
    for t in tags:
        cid = tag_to_chunk.get(t)
        ch = chunks_by_id.get(cid)
        if ch and site and ch.get("site") not in (site, "ALL"):
            errors.append(f"引用标签 {t} 的适用站点为 {ch.get('site')}，与本单站点 {site} 不符")

    # 金额一致性（数字来自规则引擎）
    rc = state.get("refund_calc") or {}
    action_type = d.get("action_type", "REPLY_ONLY")
    if action_type == "CREATE_REFUND_TICKET" and rc.get("eligible") and rc.get("refund_amount"):
        amt = str(rc["refund_amount"])
        if amt not in answer:
            errors.append(f"退款金额与规则引擎结果不一致：应为 {amt}")

    # 订单不存在禁止建单
    of = state.get("order_facts")
    if of and of.get("found") is False and action_type != "REPLY_ONLY":
        errors.append("订单号未查到，禁止创建退款/取消工单")

    risk_level = "low" if action_type == "REPLY_ONLY" else "high"
    verify_failed = bool(errors) and int(state.get("generation_retry_count", 0)) >= max_gen_retry
    return {
        "verify_errors": errors,
        "risk_level": risk_level,
        "verify_failed": verify_failed,
        "trace": [_trace_event("verify", t0, passed=(not errors), failed_hard=verify_failed, errors=errors)],
    }


# 11. approval_gate（纯 interrupt 与恢复值解析，零数据库/外部副作用！）
def approval_gate(state: dict, config) -> dict:
    t0 = time.perf_counter()
    d = state.get("draft") or {}
    rc = state.get("refund_calc") or {}
    payload = {
        "proposal": d.get("action_summary") or "售后审批申请",
        "action_type": d.get("action_type"),
        "order_id": state.get("order_id"),
        "site": state.get("site"),
        "amount": rc.get("refund_amount", "0.00"),
        "currency": rc.get("currency", "USD"),
        "draft_answer": d.get("answer", ""),
        "initiator_user_id": state.get("initiator_user_id"),
    }
    # 首行执行 interrupt；恢复时本节点从头重跑，interrupt 返回外部 resume 值
    result = interrupt(payload)
    if not isinstance(result, dict):
        result = {"decision": "reject", "comment": "非法审批恢复格式"}
    decision = result.get("decision")
    status = "approved" if decision == "approve" else "rejected"
    return {
        "approval_status": status,
        "reviewer_id": result.get("reviewer_id"),
        "review_comment": str(result.get("comment", "") or ""),
        "approved_text": d.get("answer", "") if status == "approved" else "",
        "trace": [_trace_event("approval_gate", t0, decision=status)],
    }


# 12. execute_action（仅审批通过后落幂等工单）
def execute_action(state: dict, config) -> dict:
    t0 = time.perf_counter()
    cfg = _cfg(config)
    d = state.get("draft") or {}
    if state.get("approval_status") != "approved" or d.get("action_type") == "REPLY_ONLY":
        return {"trace": [_trace_event("execute_action", t0, skipped=True)]}

    as_of_date = state.get("as_of_date") or cfg.get("as_of_date", "2026-12-24")
    result = create_aftersale_ticket(
        thread_id=state["thread_id"],
        initiator_user_id=state["initiator_user_id"],
        order_id=state.get("order_id") or "",
        action_type=d["action_type"],
        reviewer_id=state.get("reviewer_id"),
        review_comment=state.get("review_comment", ""),
        draft_text=d.get("answer", ""),
        approved_text=state.get("approved_text", ""),
        as_of_date=as_of_date,
        db_path=cfg.get("db_path"),
    )
    return {
        "ticket_result": result.model_dump(),
        "trace": [_trace_event("execute_action", t0, ticket_id=result.ticket_id, created=result.created)],
    }


# 13. finalize（统一出口：组装响应、写回消息历史、落脱敏 trace 日志）
def finalize(state: dict, config) -> dict:
    t0 = time.perf_counter()
    cfg = _cfg(config)
    db_path = cfg.get("db_path")
    d = state.get("draft") or {}
    missing = state.get("missing_slots", [])
    app_status = state.get("approval_status", "not_required")
    verify_failed = bool(state.get("verify_failed"))

    citations = []
    chunks_by_id = {c["chunk_id"]: c for c in state.get("candidate_chunks", [])}
    tag_map = state.get("tag_to_chunk", {})
    for tag in d.get("source_tags", []) or []:
        cid = tag_map.get(tag)
        ch = chunks_by_id.get(cid)
        if ch:
            citations.append({
                "tag": tag,
                "chunk_id": ch["chunk_id"],
                "doc_id": ch["doc_id"],
                "section_path": ch["section_path"],
                "source_name": ch["source_name"],
                "site": ch["site"],
                "effective_date": ch["effective_date"],
                "excerpt": ch["text"][:200],
            })

    review_info = None
    if state.get("reviewer_id"):
        review_info = {"reviewer_id": state["reviewer_id"], "comment": state.get("review_comment", "")}

    proposed_action = None
    if d.get("action_type") and d.get("action_type") != "REPLY_ONLY":
        proposed_action = {
            "action_type": d.get("action_type"),
            "action_summary": d.get("action_summary", ""),
            "risk_level": state.get("risk_level", "high"),
            "amount": (state.get("refund_calc") or {}).get("refund_amount", "0.00"),
            "currency": (state.get("refund_calc") or {}).get("currency", "USD"),
        }

    ticket_info = None
    if state.get("ticket_result"):
        tr = state["ticket_result"]
        ticket_info = {
            "ticket_id": tr.get("ticket_id"),
            "status": tr.get("status"),
            "created": tr.get("created"),
            "amount": tr.get("amount"),
            "currency": tr.get("currency"),
            "order_id": tr.get("order_id"),
        }

    if missing:
        status = "clarifying"
        answer = d.get("answer", "")
        approved_text = ""
    elif verify_failed:
        status = "completed"
        approved_text = ""
        of = state.get("order_facts") or {}
        answer = "系统对该答复的来源引用或金额校验未能通过，已自动拦截并停止发送草稿。"
        if of.get("found"):
            answer += f"已为您核实的订单事实：订单 {of.get('order_id')}（{of.get('site')} 站）状态 {of.get('status')}。"
        answer += "建议联系主管或人工售后专员进一步处理。"
        proposed_action = None
    elif app_status == "rejected":
        status = "completed"
        approved_text = ""
        reason = state.get("review_comment") or "主管审核未通过"
        answer = f"本次售后申请未通过审批（审批意见：{reason}）。未生成任何退款或取消执行工单，您的订单仍保持原状态。"
    elif app_status == "approved" and state.get("ticket_result"):
        status = "completed"
        tr = state["ticket_result"]
        if tr.get("error"):
            approved_text = ""
            answer = f"审批已记录，但工单落库时校验未通过（{tr.get('error')}），未生成有效工单。"
        else:
            approved_text = d.get("answer", "")
            dedup_note = "（检测到相同申请已存在工单，系统已自动去重，未重复建单）" if not tr.get("created") else ""
            answer = (
                f"{approved_text}\n\n【审批结果】本次申请已由主管（{state.get('reviewer_id')}）审批通过{dedup_note}，"
                f"生成售后工单号 {tr.get('ticket_id')}，当前状态为「待后台执行」，金额 {tr.get('amount')} {tr.get('currency')}。"
                "实际处理与到账以支付渠道结果为准。"
            )
            # 追加引用对应依据说明（不改变金额）
            if citations:
                tags_str = " ".join(f"[{c['tag']}]" for c in citations[:2])
                answer += f"\n依据参考：{tags_str}"
    else:
        status = "completed"
        answer = d.get("answer", "")
        approved_text = answer

    if not missing and state.get("playbook_type") != "SAFE_FIXED":
        answer = filter_output_text(answer)
    elif missing:
        answer = answer + f"\n\n{DISCLAIMER}" if DISCLAIMER not in answer else answer
    else:
        # SAFE_FIXED 也加统一边界提示（若未含）
        if DISCLAIMER not in answer:
            answer = answer + f"\n\n{DISCLAIMER}"

    facts_summary = None
    if state.get("refund_calc"):
        rc = state["refund_calc"]
        facts_summary = {
            "eligible": rc.get("eligible"),
            "refund_amount": rc.get("refund_amount"),
            "currency": rc.get("currency"),
            "days_since_delivery": rc.get("days_since_delivery"),
            "explanation_brief": rc.get("explanation_brief"),
        }

    final_resp = {
        "thread_id": state.get("thread_id", ""),
        "status": status,
        "answer": answer,
        "draft_text": "" if verify_failed else d.get("answer", ""),
        "approved_text": approved_text,
        "citations": citations,
        "facts_summary": facts_summary,
        "proposed_action": proposed_action,
        "approval_status": app_status if not missing else "not_required",
        "review": review_info,
        "ticket": ticket_info,
        "playbook_type": state.get("playbook_type", "DIRECT_CLEAR"),
        "meta": {
            "long_term_memory_loaded": len(state.get("long_term_memories") or []),
            "retrieval_retry_count": state.get("retrieval_retry_count", 0),
            "generation_retry_count": state.get("generation_retry_count", 0),
            "tool_trace": state.get("tool_trace", [])[-6:],
            "degraded": state.get("degraded", False),
            "prompt_version": PROMPT_VERSION,
            "safety_rule_version": SAFETY_RULE_VERSION,
            "llm_call_count": getattr(cfg.get("model_adapter"), "call_count", 0),
            "llm_token_usage": getattr(cfg.get("model_adapter"), "token_usage", 0),
        },
    }

    # 写入白名单跨会话长期记忆（失败不影响主流程）
    saved_mem_count = 0
    if cfg.get("long_term_memory_enabled", True):
        try:
            saved_mem_count = save_session_memories(
                state,
                as_of_date=state.get("as_of_date") or cfg.get("as_of_date", "2026-12-24"),
                db_path=db_path,
                max_items=int(cfg.get("long_term_memory_limit", 8)),
            )
        except Exception:
            logger.exception("event=memory_write_failed thread_id=%s user_id=%s", state.get("thread_id"), state.get("owner_user_id"))
            saved_mem_count = 0
    final_resp["meta"]["long_term_memories_saved"] = saved_mem_count

    # 落 request_logs（落日志前强制脱敏，失败不影响主流程）
    try:
        import json
        safe_trace = redact_for_log(json.dumps(state.get("trace", []), ensure_ascii=False, default=str))
        safe_query = redact_for_log(state.get("query", ""))
        total_latency = sum(float(t.get("latency_ms", 0)) for t in state.get("trace", []))
        with get_conn(db_path) as conn:
            conn.execute(
                """
                INSERT INTO request_logs (thread_id, user_id, run_id, user_query, intent, playbook_type, degraded,
                    final_json, trace_json, latency_ms, total_tokens, rule_version, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    state.get("thread_id", ""), state.get("owner_user_id", ""), cfg.get("run_id", ""),
                    safe_query, state.get("intent", ""), state.get("playbook_type", ""),
                    1 if state.get("degraded") else 0, redact_for_log(json.dumps(final_resp, ensure_ascii=False)),
                    safe_trace, int(total_latency), int(state.get("total_tokens", 0) or getattr(cfg.get("model_adapter"), "token_usage", 0)), SAFETY_RULE_VERSION, utc_now_iso(),
                ),
            )
    except Exception:
        logger.exception("event=request_log_write_failed thread_id=%s run_id=%s", state.get("thread_id"), cfg.get("run_id"))

    return {
        "final_response": final_resp,
        "messages": [AIMessage(content=answer)],
        "trace": [_trace_event("finalize", t0, status=status)],
    }
