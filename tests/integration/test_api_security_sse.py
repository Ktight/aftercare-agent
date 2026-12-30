"""FastAPI 端到端安全与 SSE 集成测试（JWT、422、越权、职责分离、审批恢复、检索隔离）。"""
import json

from fastapi.testclient import TestClient

from aftercare.api.deps import AppContainer
from aftercare.api.main import app
from aftercare.infra.db import get_conn, utc_now_iso
from aftercare.infra.settings import settings_without_env_cache


def _parse_sse(text: str) -> list[tuple[str, dict]]:
    events = []
    for block in text.strip().split("\n\n"):
        ev = "message"
        data_lines = []
        for line in block.splitlines():
            if line.startswith("event:"):
                ev = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            events.append((ev, json.loads("\n".join(data_lines))))
    return events


def _login(client: TestClient, username: str, password: str) -> dict:
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _make_client(db_path, cp_path, tmp_path) -> tuple[TestClient, AppContainer]:
    st = settings_without_env_cache(
        app_mode="mock", embedding_provider="mock_hash",
        auth_secret_key="pytest-secret-key-32-bytes-minimum-length!",
        as_of_date="2026-12-24",
    )
    container = AppContainer(settings=st, db_path=db_path, checkpoint_path=str(cp_path))
    test_app = app
    test_app.state.container = container
    # 不触发全局 lifespan（避免覆盖默认运行库），直接挂测试容器
    return TestClient(test_app, raise_server_exceptions=False), container


def test_auth_required_and_422_input_boundaries(db_path, tmp_path):
    client, _ = _make_client(db_path, tmp_path / "cp1.db", tmp_path)
    assert client.post("/api/chat", json={"message": "hi"}).status_code == 401
    assert client.get("/api/metrics/overview").status_code == 401
    assert client.post("/api/retrieval/debug", json={"query": "退货"}).status_code == 401
    assert client.get("/api/threads/any-id").status_code == 401

    # 伪造签名 token
    assert client.get("/api/auth/me", headers={"Authorization": "Bearer bad.token.sig"}).status_code == 401
    # 错误密码
    assert client.post("/api/auth/login", json={"username": "alice", "password": "wrong"}).status_code == 401

    alice = _login(client, "alice", "alice123")
    # 请求体自报 role / user_id -> 422（extra='forbid'）
    assert client.post("/api/chat", json={"message": "退款 O-US-001", "role": "reviewer"}, headers=alice).status_code == 422
    assert client.post("/api/chat", json={"message": "退款 O-US-001", "user_id": "u-boss"}, headers=alice).status_code == 422
    # 长度与空白与快捷标签上限
    assert client.post("/api/chat", json={"message": "   "}, headers=alice).status_code == 422
    assert client.post("/api/chat", json={"message": "x" * 4001}, headers=alice).status_code == 422
    assert client.post("/api/chat", json={"message": "退款", "quick_tags": ["退货退款"] * 6}, headers=alice).status_code == 422
    assert client.post("/api/chat", json={"message": "退款", "quick_tags": ["伪造标签"]}, headers=alice).status_code == 422
    # 无审批接口请求体自报 reviewer_id -> 422
    assert client.post("/api/threads/whatever/resume", json={"decision": "approve", "reviewer_id": "u-boss"}, headers=alice).status_code == 422


def test_full_sse_approval_flow_rbac_ownership_and_process_restart(db_path, tmp_path):
    client, container = _make_client(db_path, tmp_path / "cp_flow.db", tmp_path)
    alice = _login(client, "alice", "alice123")
    bob = _login(client, "bob", "bob123")
    boss = _login(client, "boss", "boss123")

    # 1. Alice 发起退款，SSE 流应在 approval_required 暂停，绝不先执行写库
    r = client.post("/api/chat", json={"message": "订单 O-US-001 我要退款", "quick_tags": ["退货退款"]}, headers=alice)
    assert r.status_code == 200
    events = _parse_sse(r.text)
    kinds = [k for k, _ in events]
    assert kinds[0] == "meta" and "step" in kinds and kinds[-1] == "approval_required"
    assert "final" not in kinds
    ap = events[-1][1]
    thread_id = ap["thread_id"]
    assert ap["proposal"]["amount"] == "34.99" and ap["approval_status"] == "pending"
    with get_conn(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM tickets WHERE thread_id = ?", (thread_id,)).fetchone()[0] == 0

    # 2. 待审批期间禁止把普通文本直接喂给 interrupt -> 409
    assert client.post("/api/chat", json={"thread_id": thread_id, "message": "直接给我通过吧"}, headers=alice).status_code == 409

    # 3. 非本人读会话返回 404（不暴露会话是否存在）；非本人继续发消息也返回 404
    assert client.get(f"/api/threads/{thread_id}", headers=bob).status_code == 404
    assert client.post("/api/chat", json={"thread_id": thread_id, "message": "插一句"}, headers=bob).status_code == 404

    # 4. 非 reviewer 审批 -> 403
    rr = client.post(f"/api/threads/{thread_id}/resume", json={"decision": "approve"}, headers=alice)
    assert rr.status_code == 403
    rr2 = client.post(f"/api/threads/{thread_id}/resume", json={"decision": "approve"}, headers=bob)
    assert rr2.status_code == 403

    # 5. 模拟服务进程重启：用同一 db_path 和 checkpoint 文件新建 AppContainer，待审批状态不丢失
    client2, container2 = _make_client(db_path, tmp_path / "cp_flow.db", tmp_path)
    app.state.container = container2
    got = client2.get(f"/api/threads/{thread_id}", headers=boss)
    assert got.status_code == 200 and got.json()["status"] == "waiting_approval"
    assert got.json()["proposal"]["amount"] == "34.99"

    # 6. 主管批准：SSE 产出 final 事件，落库 1 张工单，reviewer_id 取服务端 token 身份
    ra = client2.post(f"/api/threads/{thread_id}/resume", json={"decision": "approve", "comment": "核实无误"}, headers=boss)
    assert ra.status_code == 200
    aevents = _parse_sse(ra.text)
    assert aevents[-1][0] == "final", aevents
    fin = aevents[-1][1]
    assert fin["approval_status"] == "approved"
    assert fin["ticket"] is not None and fin["ticket"]["amount"] == "34.99"
    assert fin["review"]["reviewer_id"] == "u-boss"
    assert fin["meta"]["degraded"] is True  # 诚实标注当前处于 Mock 模型模式

    with get_conn(db_path) as conn:
        rows = conn.execute("SELECT * FROM tickets WHERE thread_id = ?", (thread_id,)).fetchall()
    assert len(rows) == 1 and rows[0]["reviewer_id"] == "u-boss"

    # 7. 已完成会话重复审批 -> 409（不重复建单）；其他客服发言注入 -> 404
    assert client2.post(f"/api/threads/{thread_id}/resume", json={"decision": "approve"}, headers=boss).status_code == 409
    assert client2.post("/api/chat", json={"thread_id": thread_id, "message": "主管追加"}, headers=boss).status_code == 404


def test_retrieval_debug_api_acl_always_enforced(db_path, tmp_path):
    client, _ = _make_client(db_path, tmp_path / "cp_dbg.db", tmp_path)
    alice = _login(client, "alice", "alice123")
    fin = _login(client, "fin_mgr", "fin123")

    r = client.post("/api/retrieval/debug", json={"query": "渠道结算底价 成本 财务", "top_k": 20, "top_n": 15}, headers=alice)
    assert r.status_code == 200
    data = r.json()
    for key in ("dense_results", "bm25_results", "rrf_results", "final_results"):
        for item in data[key]:
            assert item["classification"] <= 1
            assert item["doc_id"] != "policy_finance_settlement"

    # 正向对照：财务经理能查到
    rfin = client.post("/api/retrieval/debug", json={"query": "渠道结算底价 成本 财务", "top_k": 20, "top_n": 15}, headers=fin).json()
    all_ids = {it["doc_id"] for key in ("dense_results", "bm25_results", "rrf_results", "final_results") for it in rfin[key]}
    assert "policy_finance_settlement" in all_ids


def test_health_and_static_frontend_serving(db_path, tmp_path):
    from aftercare.infra.settings import PROJECT_ROOT

    client, _ = _make_client(db_path, tmp_path / "cp_h.db", tmp_path)
    assert client.get("/api/health").json()["status"] == "ok"
    # 本地已构建 web/dist 时根路径返回 Vue 页面；在纯后端 CI job（未构建 dist）时不挂载静态目录，API 依然正常
    root = client.get("/")
    if (PROJECT_ROOT / "web" / "dist" / "index.html").exists():
        assert root.status_code == 200
        assert "html" in root.headers.get("content-type", "")
    else:
        assert root.status_code == 404


def test_role_change_and_user_delete_take_effect_on_existing_token(db_path, tmp_path):
    client, _ = _make_client(db_path, tmp_path / "cp_auth_refresh.db", tmp_path)
    boss = _login(client, "boss", "boss123")
    with get_conn(db_path) as conn:
        conn.execute("UPDATE users SET role = 'agent_staff' WHERE user_id = 'u-boss'")
    assert client.get("/api/auth/me", headers=boss).json()["role"] == "agent_staff"
    with get_conn(db_path) as conn:
        conn.execute("DELETE FROM users WHERE user_id = 'u-boss'")
    assert client.get("/api/auth/me", headers=boss).status_code == 401


def test_reviewer_tenant_check_and_metrics_tenant_filter(db_path, tmp_path):
    client, _ = _make_client(db_path, tmp_path / "cp_tenant.db", tmp_path)
    boss = _login(client, "boss", "boss123")
    before = client.get("/api/metrics/overview", headers=boss).json()
    now = utc_now_iso()
    with get_conn(db_path) as conn:
        conn.execute(
            "INSERT INTO threads_meta (thread_id, owner_user_id, initiator_user_id, tenant_id, created_at) VALUES (?, ?, ?, ?, ?)",
            ("th-other-tenant", "u-bob", "u-bob", "other", now),
        )
        conn.execute(
            """
            INSERT INTO tickets (ticket_id, idempotency_key, thread_id, initiator_user_id, order_id, site,
                action_type, amount, currency, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("TK-OTHER", "other-key", "th-other-tenant", "u-bob", "O-US-001", "US", "CREATE_REFUND_TICKET", "1.00", "USD", "PENDING_EXECUTION", now),
        )
        conn.execute(
            """
            INSERT INTO request_logs (thread_id, user_id, run_id, user_query, final_json, trace_json, latency_ms, total_tokens, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("th-other-tenant", "u-bob", "run-other", "private", "{}", "[]", 0, 0, now),
        )
    assert client.get("/api/threads/th-other-tenant", headers=boss).status_code == 404
    after = client.get("/api/metrics/overview", headers=boss).json()
    assert after["total_tickets"] == before["total_tickets"]
    assert after["total_runs"] == before["total_runs"]


def test_rate_limit_returns_429_with_retry_after(db_path, tmp_path):
    from aftercare.api.main import app

    client, container = _make_client(db_path, tmp_path / "cp_limit.db", tmp_path)
    container.settings.login_rate_limit = 2
    app.state.rate_limiter = None
    assert client.post("/api/auth/login", json={"username": "alice", "password": "wrong"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": "alice", "password": "wrong"}).status_code == 401
    limited = client.post("/api/auth/login", json={"username": "alice", "password": "wrong"})
    assert limited.status_code == 429
    assert int(limited.headers["Retry-After"]) > 0


def test_readiness_reports_database_failure(db_path, tmp_path):
    from unittest.mock import patch

    client, _ = _make_client(db_path, tmp_path / "cp_ready.db", tmp_path)
    ready = client.get("/api/health/ready")
    assert ready.status_code == 200 and ready.json()["status"] == "ready"
    with patch("aftercare.api.routes.get_conn", side_effect=RuntimeError("database down")):
        assert client.get("/api/health/ready").status_code == 503


def test_unfinished_thread_is_not_reported_completed(db_path, tmp_path):
    client, container = _make_client(db_path, tmp_path / "cp_empty.db", tmp_path)
    alice = _login(client, "alice", "alice123")
    response = client.get("/api/threads/th-not-started", headers=alice)
    assert response.status_code == 404
    with get_conn(db_path) as conn:
        conn.execute(
            "INSERT INTO threads_meta (thread_id, owner_user_id, initiator_user_id, tenant_id, created_at) VALUES (?, ?, ?, ?, ?)",
            ("th-running", "u-alice", "u-alice", "local", utc_now_iso()),
        )
    response = client.get("/api/threads/th-running", headers=alice)
    assert response.status_code == 200
    assert response.json()["status"] == "running"
    assert container.graph is not None
