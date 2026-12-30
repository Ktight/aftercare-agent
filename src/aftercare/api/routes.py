"""FastAPI 路由（JWT 认证 + 权限隔离 + SSE 流式 + 审批中断恢复）。"""
import html
import json
import logging
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from langchain_core.messages import HumanMessage
from langgraph.types import Command

from aftercare.api.deps import AppContainer, get_container
from aftercare.api.rate_limit import rate_limit
from aftercare.infra.auth import create_access_token, get_current_access, get_token_user_from_row, verify_password
from aftercare.infra.db import get_conn, row_to_dict, utc_now_iso
from aftercare.schemas.messages import ChatRequest, LoginRequest, ResumeRequest, RetrievalDebugRequest
from aftercare.schemas.security import AccessContext

router = APIRouter()
logger = logging.getLogger(__name__)

NODE_STEP_LABELS = {
    "parse_request": "已完成身份要素与权限解析",
    "clarify": "信息不完整，准备追问补充",
    "agent_tools": "模型判断是否需要查询业务工具",
    "tools": "已执行只读工具查询",
    "ensure_order_facts": "已核实订单实时事实并完成规则金额计算",
    "retrieve": "已完成 ACL 权限过滤与混合政策检索",
    "grade_evidence": "已完成证据充分性评估",
    "rewrite_query": "证据不足，正在改写查询词",
    "generate": "已按沟通策略生成答复草稿",
    "verify": "已完成引用与金额程序校验",
    "approval_gate": "进入人工审批闸门",
    "execute_action": "已按审批结果处理工单落库",
    "finalize": "已汇总最终答复与审计日志",
}


def _sse(event: str, payload: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _build_citations_from_values(values: dict) -> list[dict]:
    d = values.get("draft") or {}
    chunks_by_id = {c["chunk_id"]: c for c in values.get("candidate_chunks", [])}
    tag_map = values.get("tag_to_chunk", {})
    out = []
    for tag in d.get("source_tags", []) or []:
        cid = tag_map.get(tag)
        ch = chunks_by_id.get(cid)
        if ch:
            out.append({
                "tag": tag,
                "chunk_id": ch["chunk_id"],
                "doc_id": ch["doc_id"],
                "section_path": ch["section_path"],
                "source_name": ch["source_name"],
                "site": ch["site"],
                "effective_date": ch["effective_date"],
                "excerpt": ch["text"][:200],
            })
    return out


def _has_pending_interrupt(snapshot) -> bool:
    for task in getattr(snapshot, "tasks", []) or []:
        if getattr(task, "interrupts", None):
            return True
    return False


def _ensure_thread_record(thread_id: str, access: AccessContext, create_if_missing: bool, db_path: str):
    with get_conn(db_path) as conn:
        row = row_to_dict(conn.execute("SELECT * FROM threads_meta WHERE thread_id = ?", (thread_id,)).fetchone())
        if row is None:
            if not create_if_missing:
                raise HTTPException(status_code=404, detail="会话不存在")
            conn.execute(
                "INSERT INTO threads_meta (thread_id, owner_user_id, initiator_user_id, tenant_id, created_at) VALUES (?, ?, ?, ?, ?)",
                (thread_id, access.user_id, access.user_id, access.tenant_id, utc_now_iso()),
            )
            return {"thread_id": thread_id, "owner_user_id": access.user_id, "initiator_user_id": access.user_id, "is_new": True}
        if row["tenant_id"] != access.tenant_id:
            raise HTTPException(status_code=404, detail="会话不存在")
        return row


def _run_graph_sse(graph, stream_input, config: dict, thread_id: str, is_disconnected=None):
    """在同步生成器中驱动 LangGraph stream，推送 step / approval_required / final / error 事件。"""
    yield _sse("meta", {"thread_id": thread_id})
    try:
        updates = iter(graph.stream(stream_input, config=config, stream_mode="updates"))
        while True:
            if is_disconnected is not None and is_disconnected():
                logger.info("event=client_disconnected thread_id=%s run_id=%s", thread_id, config.get("run_id"))
                return
            try:
                update = next(updates)
            except StopIteration:
                break
            if not isinstance(update, dict):
                continue
            for node_name in update.keys():
                if node_name == "__interrupt__":
                    continue
                label = NODE_STEP_LABELS.get(node_name, f"执行节点 {node_name}")
                yield _sse("step", {"node": node_name, "label": label})

        snapshot = graph.get_state(config)
        values = snapshot.values or {}
        if _has_pending_interrupt(snapshot):
            # 组装审批卡（API 派生 pending 状态，不污染图内不可变字段）
            d = values.get("draft") or {}
            rc = values.get("refund_calc") or {}
            payload = {
                "thread_id": thread_id,
                "status": "waiting_approval",
                "answer": d.get("answer", ""),
                "draft_text": d.get("answer", ""),
                "citations": _build_citations_from_values(values),
                "proposal": {
                    "action_type": d.get("action_type"),
                    "action_summary": d.get("action_summary", ""),
                    "order_id": values.get("order_id"),
                    "amount": rc.get("refund_amount", "0.00"),
                    "currency": rc.get("currency", "USD"),
                    "risk_level": "high",
                },
                "facts_summary": values.get("refund_calc"),
                "approval_status": "pending",
                "meta": {"degraded": values.get("degraded", False)},
            }
            yield _sse("approval_required", payload)
        else:
            final_resp = values.get("final_response")
            if not final_resp:
                yield _sse("error", {"code": "EMPTY_STATE", "message": "未获取到最终响应"})
            else:
                final_resp = dict(final_resp)
                final_resp["thread_id"] = thread_id
                yield _sse("final", final_resp)
    except Exception as e:
        logger.exception("event=sse_failed thread_id=%s run_id=%s", thread_id, config.get("run_id"))
        yield _sse("error", {"code": "INTERNAL", "message": f"处理异常已拦截：{type(e).__name__}。请稍后重试或联系管理员。"})


def _run_resume_sse(container, graph, config: dict, thread_id: str, payload: dict, request):
    """会话级互斥：第二个审批请求在拿到锁后重新检查，不能再恢复已消费的 interrupt。"""
    with container.thread_lock(thread_id):
        snapshot = graph.get_state(config)
        if not _has_pending_interrupt(snapshot):
            yield _sse("error", {"code": "APPROVAL_CONFLICT", "message": "该会话已被其他请求处理，请刷新审批状态"})
            return
        yield from _run_graph_sse(graph, Command(resume=payload), config, thread_id, request.state.is_client_disconnected)


# ---------------- 认证接口 ----------------

@router.post("/api/auth/login", dependencies=[rate_limit("login")])
def login(body: LoginRequest, container: AppContainer = Depends(get_container)):
    with get_conn(container.db_path) as conn:
        row = conn.execute("SELECT * FROM users WHERE username = ?", (body.username.strip(),)).fetchone()
        if row is None or not verify_password(body.password, row["password_hash"]):
            raise HTTPException(status_code=401, detail="用户名或密码错误")
        u = get_token_user_from_row(row)
        token = create_access_token(u, container.settings)
        return {
            "access_token": token,
            "token_type": "bearer",
            "user": {"username": u.username, "role": u.role, "dept": u.dept, "clearance": u.clearance},
        }


@router.get("/api/auth/me")
def me(access: AccessContext = Depends(get_current_access)):
    return access.model_dump()


# ---------------- 业务接口（全部强制 JWT） ----------------

@router.post("/api/chat", dependencies=[rate_limit("chat")])
def chat(
    body: ChatRequest,
    request: Request,
    access: AccessContext = Depends(get_current_access),
    container: AppContainer = Depends(get_container),
):
    thread_id = body.thread_id or f"th-{uuid4().hex[:12]}"
    thread_row = _ensure_thread_record(thread_id, access, True, container.db_path)
    # 只有会话属主本人可继续发言，防止主管向客服会话写入消息改变 initiator 语义（审批请走 /resume）
    if thread_row["owner_user_id"] != access.user_id:
        raise HTTPException(status_code=404, detail="会话不存在")

    run_id = f"run-{uuid4().hex[:10]}"
    config = container.runnable_config(thread_id, run_id)

    # 防呆：若该会话正处于 interrupt 待审批挂起，禁止把普通文本直接喂给 interrupt（返回 409）
    snapshot = container.graph.get_state(config)
    if _has_pending_interrupt(snapshot):
        raise HTTPException(status_code=409, detail="当前会话有待审批事项，请先在审批卡片处理（批准或拒绝），或新建会话。")

    init_input = {
        "thread_id": thread_id,
        "access_dict": access.model_dump(),
        "owner_user_id": thread_row["owner_user_id"],
        "initiator_user_id": thread_row["initiator_user_id"],
        "query": body.message,
        "as_of_date": container.settings.as_of_date,
        "quick_tags": body.quick_tags,
        "degraded": container.is_degraded_mode,
        "messages": [HumanMessage(content=body.message)],
    }
    return StreamingResponse(
        _run_graph_sse(container.graph, init_input, config, thread_id, request.state.is_client_disconnected),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/api/threads/{thread_id}/resume", dependencies=[rate_limit("resume")])
def resume(
    thread_id: str,
    body: ResumeRequest,
    request: Request,
    access: AccessContext = Depends(get_current_access),
    container: AppContainer = Depends(get_container),
):
    thread_row = _ensure_thread_record(thread_id, access, False, container.db_path)
    # 审批角色硬校验：只有 reviewer 角色可审批
    if access.role != "reviewer":
        raise HTTPException(status_code=403, detail="无审批权限：只有售后主管（reviewer 角色）可执行审批")
    # 职责分离：发起人不能批准自己的工单
    if thread_row["initiator_user_id"] == access.user_id:
        raise HTTPException(status_code=403, detail="发起人不能审批自己提交的工单")

    run_id = f"resume-{uuid4().hex[:8]}"
    config = container.runnable_config(thread_id, run_id)
    snapshot = container.graph.get_state(config)
    if not _has_pending_interrupt(snapshot):
        raise HTTPException(status_code=409, detail="当前会话不在待审批状态（可能已完成审批或尚未发起审批）")

    # 审批人 reviewer_id 强制写服务端 token 的 user_id
    resume_payload = {"decision": body.decision, "reviewer_id": access.user_id, "comment": body.comment}
    return StreamingResponse(
        _run_resume_sse(container, container.graph, config, thread_id, resume_payload, request),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/api/threads/{thread_id}")
def get_thread(
    thread_id: str,
    access: AccessContext = Depends(get_current_access),
    container: AppContainer = Depends(get_container),
):
    thread_row = _ensure_thread_record(thread_id, access, False, container.db_path)
    if thread_row["owner_user_id"] != access.user_id and access.role != "reviewer":
        raise HTTPException(status_code=404, detail="会话不存在")

    config = container.runnable_config(thread_id, f"get-{uuid4().hex[:6]}")
    snapshot = container.graph.get_state(config)
    values = snapshot.values or {}
    pending = _has_pending_interrupt(snapshot)

    if values.get("final_response"):
        resp = dict(values["final_response"])
    else:
        d = values.get("draft") or {}
        resp = {
            "thread_id": thread_id,
            "status": "draft" if d.get("answer") else "running",
            "answer": d.get("answer", ""),
            "draft_text": d.get("answer", ""),
            "citations": _build_citations_from_values(values),
            "meta": {},
        }

    resp["thread_id"] = thread_id
    if pending:
        rc = values.get("refund_calc") or {}
        d = values.get("draft") or {}
        resp["status"] = "waiting_approval"
        resp["approval_status"] = "pending"
        resp["answer"] = resp.get("draft_text") or d.get("answer", "")
        resp["citations"] = _build_citations_from_values(values)
        resp["proposal"] = {
            "action_type": d.get("action_type"),
            "action_summary": d.get("action_summary", ""),
            "amount": rc.get("refund_amount", "0.00"),
            "currency": rc.get("currency", "USD"),
        }

    # 附带已落库工单列表（供「已保存修改重读」验证与前端展示）
    with get_conn(container.db_path) as conn:
        tickets = [row_to_dict(r) for r in conn.execute("SELECT ticket_id, order_id, amount, currency, status, reviewer_id, review_comment, draft_text, approved_text, version FROM tickets WHERE thread_id = ?", (thread_id,)).fetchall()]
    resp["persisted_tickets"] = tickets
    return resp


@router.post("/api/retrieval/debug")
def retrieval_debug(
    body: RetrievalDebugRequest,
    access: AccessContext = Depends(get_current_access),
    container: AppContainer = Depends(get_container),
):
    # ACL 权限过滤强制开启，忽略任何外部关过滤尝试（模型里根本没有该参数）
    result = container.retrieval_service.debug_search(
        body.query, access=access, site=body.site,
        top_k=body.top_k, top_n=body.top_n, rerank=body.rerank,
        as_of_date=container.settings.as_of_date,
    )
    return result


@router.get("/api/metrics/overview")
def metrics_overview(access: AccessContext = Depends(get_current_access), container: AppContainer = Depends(get_container)):
    with get_conn(container.db_path) as conn:
        # 保持现有角色可读，避免影响前端指标页；通过会话归属限定当前租户
        total = conn.execute("SELECT COUNT(*) FROM tickets WHERE thread_id IN (SELECT thread_id FROM threads_meta WHERE tenant_id = ?)", (access.tenant_id,)).fetchone()[0]
        by_status = [row_to_dict(r) for r in conn.execute("SELECT status, COUNT(*) AS count FROM tickets WHERE thread_id IN (SELECT thread_id FROM threads_meta WHERE tenant_id = ?) GROUP BY status", (access.tenant_id,)).fetchall()]
        recent_logs = conn.execute("SELECT COUNT(*) FROM request_logs WHERE thread_id IN (SELECT thread_id FROM threads_meta WHERE tenant_id = ?)", (access.tenant_id,)).fetchone()[0]
        mock_fallbacks = conn.execute("SELECT COUNT(*) FROM request_logs WHERE degraded = 1 AND thread_id IN (SELECT thread_id FROM threads_meta WHERE tenant_id = ?)", (access.tenant_id,)).fetchone()[0]
    return {
        "total_tickets": total,
        "tickets_by_status": by_status,
        "total_runs": recent_logs,
        "degraded_runs": mock_fallbacks,
        "mode": container.settings.app_mode,
    }


@router.get("/api/health")
def health():
    return {"status": "ok"}


@router.get("/api/health/ready")
def readiness(container: AppContainer = Depends(get_container)):
    try:
        with get_conn(container.db_path) as conn:
            conn.execute("SELECT 1").fetchone()
    except Exception as e:
        logger.exception("event=readiness_failed error_type=%s", type(e).__name__)
        raise HTTPException(status_code=503, detail="数据库暂不可用")
    return {"status": "ready", "database": container.settings.db_backend, "vector_store": container.settings.vector_store_backend}

# ---------------- OAuth SSO 第三方登录（飞书 v3 PKCE / 企微扫码） ----------------

@router.get("/api/auth/sso/providers")
def sso_providers(container: AppContainer = Depends(get_container)):
    from aftercare.infra.oauth_sso import sso_enabled_providers
    return sso_enabled_providers(container.settings)


@router.get("/api/auth/{provider}/login")
def sso_login_redirect(provider: str, container: AppContainer = Depends(get_container)):
    from aftercare.infra.oauth_sso import build_authorize_url

    provider_l = provider.lower()
    if provider_l not in ("feishu", "wecom"):
        raise HTTPException(status_code=404, detail="不支持的 SSO 提供方（仅支持 feishu / wecom）")
    try:
        url, _state = build_authorize_url(provider_l, container.settings)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return RedirectResponse(url=url, status_code=302)


def _sso_result_html(ok: bool, title: str, token: str | None = None, user_info: dict | None = None, status_code: int = 200) -> HTMLResponse:
    safe_title = html.escape(title)
    if ok and token and user_info:
        payload_js = json.dumps({"token": token, "user": user_info}, ensure_ascii=False).replace("</", r"<\/")
        body_html = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>{safe_title}</title></head>
<body style="font-family:sans-serif;background:#f6f9ff;padding:40px;text-align:center">
<h3>{safe_title}</h3><p>正在进入售后工作台...</p>
<script>
const payload = {payload_js};
localStorage.setItem('aftercare_token', payload.token);
localStorage.setItem('aftercare_user', JSON.stringify(payload.user));
window.location.replace('/');
</script>
</body></html>"""
    else:
        body_html = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>登录未成功</title></head>
<body style="font-family:sans-serif;background:#f6f9ff;padding:40px;text-align:center">
<h3 style="color:#c2410c">{safe_title}</h3>
<p><a href="/">返回登录页</a></p>
</body></html>"""
    return HTMLResponse(content=body_html, status_code=status_code)


@router.get("/api/auth/{provider}/callback")
def sso_callback(
    provider: str,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    container: AppContainer = Depends(get_container),
):
    from aftercare.infra.oauth_sso import authenticate_sso_user

    provider_l = provider.lower()
    if provider_l not in ("feishu", "wecom"):
        return _sso_result_html(False, "不支持的 SSO 提供方", status_code=404)
    if error:
        return _sso_result_html(False, f"你已取消或拒绝了授权（{error}）", status_code=400)
    if not code or not state:
        return _sso_result_html(False, "回调缺少 code 或 state 参数", status_code=400)
    try:
        u = authenticate_sso_user(provider_l, code, state, container.settings, db_path=container.db_path)
    except PermissionError as e:
        return _sso_result_html(False, f"安全校验拦截：{e}", status_code=403)
    except (ValueError, RuntimeError) as e:
        return _sso_result_html(False, f"第三方登录未完成：{e}", status_code=400)
    except Exception:
        logger.exception("event=sso_callback_failed provider=%s", provider_l)
        return _sso_result_html(False, "第三方登录处理异常，请检查应用配置与网络", status_code=500)

    token = create_access_token(u, container.settings)
    user_info = {"username": u.username, "role": u.role, "dept": u.dept, "clearance": u.clearance}
    label = "飞书" if provider_l == "feishu" else "企业微信"
    return _sso_result_html(True, f"已通过 {label} 身份验证", token=token, user_info=user_info)


# ---------------- 跨会话长期记忆管理（仅本人可见、可清除） ----------------

@router.get("/api/memory")
def get_my_memories(
    access: AccessContext = Depends(get_current_access),
    container: AppContainer = Depends(get_container),
):
    from aftercare.memory.long_term import list_user_memories
    items = list_user_memories(access.user_id, tenant_id=access.tenant_id, limit=20, db_path=container.db_path)
    return {
        "memories": items,
        "note": "长期记忆仅作历史参考（历史订单结论快照与表达偏好），金额与订单状态始终以实时核算为准。",
    }


@router.delete("/api/memory/{memory_id}")
def delete_my_memory(
    memory_id: str,
    access: AccessContext = Depends(get_current_access),
    container: AppContainer = Depends(get_container),
):
    from aftercare.memory.long_term import delete_user_memory
    ok = delete_user_memory(memory_id, access.user_id, db_path=container.db_path)
    if not ok:
        raise HTTPException(status_code=404, detail="记忆不存在或不属于当前账号")
    return {"deleted": True}
