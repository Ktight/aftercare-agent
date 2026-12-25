"""跨会话长期记忆模块（白名单结构化记忆 + 防「快照过期」安全边界）。

为什么售后场景的跨会话记忆必须加约束：
- 如果直接把过去对话原文无约束塞进新会话，模型可能把顾客上月说的「退 100 元」当成今天的退款金额（快照过期串单）。
- 因此本模块只记录两类低风险结构化记忆，并按 (owner_user_id, tenant_id) 严格隔离：
  1. order_history：某订单在本账号下的历史交互/审批结果摘要（带日期与「仅历史参考」标记）；
  2. preference：用户明确用「以后…」表达过的表达风格偏好（不记个人手机号等 PII）。
- 使用时注入 Prompt 的独立参考区，硬性声明：金额、订单状态、可退性一律以本轮实时查询与规则引擎计算为准。
"""
import hashlib
import re
import uuid

from aftercare.infra.db import get_conn, rows_to_dicts, utc_now_iso
from aftercare.security.redact import redact_pii

_PREF_PATTERN = re.compile(r"以后.{0,16}(先.{0,4}金额|简短|简洁|简单点|用英文|讲英文|用中文)")


def _make_memory_id(owner: str, tenant: str, category: str, dedup_key: str) -> str:
    digest = hashlib.sha256(f"{owner}|{tenant}|{category}|{dedup_key}".encode("utf-8")).hexdigest()[:18]
    return f"mem-{digest}"


def load_user_memories(
    owner_user_id: str,
    tenant_id: str = "local",
    limit: int = 8,
    db_path=None,
) -> list[dict]:
    if not owner_user_id:
        return []
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM memories WHERE owner_user_id = ? AND tenant_id = ? ORDER BY updated_at DESC LIMIT ?",
            (owner_user_id, tenant_id, int(limit)),
        ).fetchall()
        return rows_to_dicts(rows)


def list_user_memories(owner_user_id: str, tenant_id: str = "local", limit: int = 20, db_path=None) -> list[dict]:
    return load_user_memories(owner_user_id, tenant_id=tenant_id, limit=limit, db_path=db_path)


def delete_user_memory(memory_id: str, owner_user_id: str, db_path=None) -> bool:
    """仅允许删除属于本人 user_id 的记忆，防止越权删他人记忆（IDOR 防护）。"""
    with get_conn(db_path) as conn:
        cur = conn.execute(
            "DELETE FROM memories WHERE memory_id = ? AND owner_user_id = ?",
            (memory_id, owner_user_id),
        )
        return (cur.rowcount or 0) > 0


def _save_one(
    conn,
    *,
    memory_id: str,
    owner_user_id: str,
    tenant_id: str,
    category: str,
    content: str,
    source_thread_id: str,
    source_order_id: str,
    now_iso: str,
) -> None:
    conn.execute(
        """
        INSERT INTO memories (
            memory_id, owner_user_id, tenant_id, category, content,
            source_thread_id, source_order_id, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(memory_id) DO UPDATE SET
            content = excluded.content,
            source_thread_id = excluded.source_thread_id,
            source_order_id = excluded.source_order_id,
            updated_at = excluded.updated_at
        """,
        (memory_id, owner_user_id, tenant_id, category, content, source_thread_id, source_order_id, now_iso, now_iso),
    )


def save_session_memories(
    state: dict,
    *,
    as_of_date: str,
    db_path=None,
    max_items: int = 8,
) -> int:
    """在 finalize 阶段把本轮可安全沉淀的事实写入长期记忆。返回新增/更新条数。"""
    owner = state.get("owner_user_id")
    if not owner:
        return 0
    # 缺参追问、安全红线拦截或待审批未完结的普通闲聊不沉淀长期事实（审批完成的订单除外）
    if state.get("missing_slots") or state.get("playbook_type") == "SAFE_FIXED" or (state.get("content_guard") or {}).get("blocked"):
        return 0

    tenant = state.get("access_dict", {}).get("tenant_id", "local")
    now_iso = utc_now_iso()
    thread_id = state.get("thread_id", "")
    saved = 0

    with get_conn(db_path) as conn:
        of = state.get("order_facts") or {}
        order_id = state.get("order_id")
        # 仅当本轮订单已给出明确结论（非挂起待审批，或已完成审批）时写入订单历史记忆
        pending_now = state.get("approval_status") == "pending" and not state.get("ticket_result")
        if of.get("found") and order_id and not pending_now:
            site = of.get("site", "")
            st_now = of.get("status", "")
            rc = state.get("refund_calc") or {}
            amt = rc.get("refund_amount", "0.00")
            curr = rc.get("currency", of.get("currency", "USD"))
            app_st = state.get("approval_status", "not_required")
            tr = state.get("ticket_result") or {}
            extra = ""
            if tr.get("ticket_id"):
                extra = f"，关联售后工单 {tr['ticket_id']}（工单状态 {tr.get('status', '')}，审批人 {state.get('reviewer_id', '')}）"
            content = (
                f"历史交互快照（{as_of_date}）：本账号曾查询订单 {order_id}（{site} 站，当时订单状态 {st_now}），"
                f"当轮规则核算可退 {amt} {curr}，当轮审批状态为 {app_st}{extra}。"
                "注意：这是历史快照，当前订单状态与可退金额必须重新实时查询。"
            )
            mid = _make_memory_id(owner, tenant, "order_history", f"order:{str(order_id).upper()}")
            # 记忆合并优先级：审批结论（approved/rejected）高于纯查询（not_required），
            # 防止后续一次「上次退款怎样了」的普通查询把「已批准+工单号」记忆覆盖成 not_required。
            _prio = {"approved": 3, "rejected": 2, "not_required": 1}
            should_write = True
            existing = conn.execute("SELECT content FROM memories WHERE memory_id = ?", (mid,)).fetchone()
            if existing is not None:
                m_old = re.search(r"审批状态为 (\w+)", str(existing[0]))
                old_st = m_old.group(1) if m_old else "not_required"
                if _prio.get(old_st, 0) > _prio.get(app_st, 0):
                    should_write = False
            if should_write:
                _save_one(
                    conn, memory_id=mid, owner_user_id=owner, tenant_id=tenant,
                    category="order_history", content=content, source_thread_id=thread_id,
                    source_order_id=str(order_id).upper(), now_iso=now_iso,
                )
                saved += 1

        query = state.get("query", "")
        if query and _PREF_PATTERN.search(query):
            safe_q = redact_pii(query).strip()[:80]
            content = f"用户表达风格偏好记录（{as_of_date}）：用户曾提出「{safe_q}」（仅作表达语气参考，不改变政策规则与金额核算）。"
            mid = _make_memory_id(owner, tenant, "preference", "pref_style")
            _save_one(
                conn, memory_id=mid, owner_user_id=owner, tenant_id=tenant,
                category="preference", content=content, source_thread_id=thread_id,
                source_order_id="", now_iso=now_iso,
            )
            saved += 1

        # 限制每个账号最多保留 max_items 条，自动淘汰最旧记录（防止无限膨胀污染上下文）
        all_rows = rows_to_dicts(
            conn.execute(
                "SELECT memory_id FROM memories WHERE owner_user_id = ? AND tenant_id = ? ORDER BY updated_at DESC",
                (owner, tenant),
            ).fetchall()
        )
        for old in all_rows[max(int(max_items), 1) :]:
            conn.execute("DELETE FROM memories WHERE memory_id = ? AND owner_user_id = ?", (old["memory_id"], owner))

    return saved


def new_internal_id() -> str:
    return uuid.uuid4().hex[:8]
