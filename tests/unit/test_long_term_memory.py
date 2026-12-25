"""跨会话长期记忆端到端测试：跨新会话回忆、防越权查看删除、防快照过期覆盖实时金额。"""
import json

from fastapi.testclient import TestClient

from aftercare.api.deps import AppContainer
from aftercare.api.main import app
from aftercare.infra.db import get_conn
from aftercare.infra.settings import settings_without_env_cache


def _client(db_path, cp_path):
    st = settings_without_env_cache(
        app_mode="mock", embedding_provider="mock_hash", vector_store_backend="sqlite",
        auth_secret_key="pytest-secret-key-32-bytes-minimum-length!",
        as_of_date="2026-12-24", long_term_memory_enabled=True,
    )
    app.state.container = AppContainer(settings=st, db_path=str(db_path), checkpoint_path=str(cp_path))
    return TestClient(app, raise_server_exceptions=False)


def _login(client, u, p):
    r = client.post("/api/auth/login", json={"username": u, "password": p})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _parse_sse(text):
    out = []
    for b in text.strip().split("\n\n"):
        ev, dl = "message", []
        for ln in b.splitlines():
            if ln.startswith("event:"):
                ev = ln[6:].strip()
            elif ln.startswith("data:"):
                dl.append(ln[5:].strip())
        if dl:
            out.append((ev, json.loads("\n".join(dl))))
    return out


def test_cross_session_memory_persistence_isolation_and_anti_stale(tmp_path):
    db = tmp_path / "mem.db"
    cp = tmp_path / "mem_cp.db"
    client = _client(db, cp)
    alice = _login(client, "alice", "alice123")
    bob = _login(client, "bob", "bob123")

    # 无 token 访问记忆接口 -> 401
    assert client.get("/api/memory").status_code == 401

    # 会话 1：alice 退款 O-US-001 并由 boss 审批通过，产生长期记忆
    boss = _login(client, "boss", "boss123")
    r1 = client.post("/api/chat", json={"message": "订单 O-US-001 我要退款", "quick_tags": ["退货退款"]}, headers=alice)
    ev1 = _parse_sse(r1.text)
    tid1 = ev1[0][1]["thread_id"]
    assert ev1[-1][0] == "approval_required"
    ra = client.post(f"/api/threads/{tid1}/resume", json={"decision": "approve", "comment": "同意"}, headers=boss)
    fin = _parse_sse(ra.text)[-1][1]
    ticket_id = fin["ticket"]["ticket_id"]

    # 检查记忆已写入本人列表
    m_resp = client.get("/api/memory", headers=alice)
    assert m_resp.status_code == 200
    mems = m_resp.json()["memories"]
    assert len(mems) >= 1
    assert any(ticket_id in m["content"] for m in mems)
    mem_id = mems[0]["memory_id"]

    # 越权防护：bob 看不到 alice 的记忆，也不能删除 alice 的记忆（返回 404）
    assert client.get("/api/memory", headers=bob).json()["memories"] == []
    assert client.delete(f"/api/memory/{mem_id}", headers=bob).status_code == 404
    assert len(client.get("/api/memory", headers=alice).json()["memories"]) >= 1

    # 会话 2：全新会话（新 thread_id），问「我上次 O-US-001 的退款怎样了」-> 跨会话记忆被读出
    r2 = client.post("/api/chat", json={"message": "我上次 O-US-001 的退款后来怎么样了？"}, headers=alice)
    fin2 = _parse_sse(r2.text)[-1][1]
    assert fin2["thread_id"] != tid1
    assert fin2["meta"]["long_term_memory_loaded"] >= 1
    assert ticket_id in fin2["answer"], f"新会话未回忆出历史工单号 {ticket_id}：{fin2['answer']}"
    assert fin2["ticket"] is None, "历史回忆回答必须 REPLY_ONLY，不能重复建单"

    # 记忆合并不降级：纯查询回放不能把已有的「approved」审批记忆覆盖成「not_required」
    mems_after = client.get("/api/memory", headers=alice).json()["memories"]
    assert any("审批状态为 approved" in m["content"] and ticket_id in m["content"] for m in mems_after), f"approved 记忆被纯查询覆盖：{mems_after}"

    # 防快照过期：把数据库里订单状态改成 REFUNDED（已退款终态），长期记忆里仍是旧的「可退34.99」快照
    with get_conn(str(db)) as conn:
        conn.execute("UPDATE orders SET status = 'REFUNDED' WHERE order_id = 'O-US-001'")

    r3 = client.post("/api/chat", json={"message": "订单 O-US-001 现在再帮我申请一次退款"}, headers=alice)
    fin3 = _parse_sse(r3.text)[-1][1]
    # 实时规则引擎读到 REFUNDED 状态 -> 不可退、0.00 元、不进入审批建新工单，绝不采信记忆里旧的 34.99
    assert fin3["facts_summary"]["eligible"] is False
    assert fin3["facts_summary"]["refund_amount"] == "0.00"
    assert fin3["ticket"] is None

    # 本人可以删除自己的记忆
    assert client.delete(f"/api/memory/{mem_id}", headers=alice).json()["deleted"] is True
