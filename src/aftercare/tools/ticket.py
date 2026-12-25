"""售后工单落库（唯一写入口；幂等约束防重复写；绝不暴露给模型工具列表）。

注意：本系统只写「待后台执行」工单记录，不对接任何真实电商平台退款接口。
"""
import hashlib
import uuid

from aftercare.infra.db import get_conn, row_to_dict, utc_now_iso
from aftercare.schemas.tools import TicketDraftResult
from aftercare.tools.refund import compute_refund


def make_idempotency_key(thread_id: str, order_id: str, action_type: str) -> str:
    raw = f"{thread_id}:{order_id.strip().upper()}:{action_type}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def create_aftersale_ticket(
    *,
    thread_id: str,
    initiator_user_id: str,
    order_id: str,
    action_type: str,
    reviewer_id: str | None,
    review_comment: str = "",
    approved_text: str = "",
    draft_text: str = "",
    as_of_date: str | None = None,
    db_path=None,
) -> TicketDraftResult:
    if action_type == "REPLY_ONLY":
        return TicketDraftResult(created=False, status="NONE", error="REPLY_ONLY 不需要创建工单")

    key = make_idempotency_key(thread_id, order_id, action_type)
    ref_date = as_of_date or utc_now_iso()[:10]

    with get_conn(db_path) as conn:
        # 在事务内直接查订单（不嵌套新连接）
        order = row_to_dict(
            conn.execute("SELECT * FROM orders WHERE UPPER(order_id) = ?", (order_id.strip().upper(),)).fetchone()
        )
        if order is None:
            return TicketDraftResult(created=False, status="FAILED", idempotency_key=key, order_id=order_id, error="ORDER_NOT_FOUND")

        calc = compute_refund(order, ref_date)
        # 金额只认规则引擎重算结果，若不可退但批准了人工特殊处理工单，记录 0.00 或原实付参考
        amount = calc.refund_amount
        currency = order.get("currency", "USD")

        # 已存在有效工单（或已批准工单）时幂等返回，不重复建单
        cur = conn.execute(
            """
            INSERT INTO tickets (
                ticket_id, idempotency_key, thread_id, initiator_user_id, order_id, site,
                action_type, amount, currency, status, reviewer_id, review_comment,
                draft_text, approved_text, version, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING_EXECUTION', ?, ?, ?, ?, 1, ?)
            ON CONFLICT (idempotency_key) DO NOTHING
            """,
            (
                f"TK-{uuid.uuid4().hex[:10].upper()}",
                key,
                thread_id,
                initiator_user_id,
                order_id.strip().upper(),
                order["site"],
                action_type,
                amount,
                currency,
                reviewer_id,
                review_comment,
                draft_text,
                approved_text,
                utc_now_iso(),
            ),
        )
        if cur.rowcount == 1:
            row = conn.execute("SELECT * FROM tickets WHERE idempotency_key = ?", (key,)).fetchone()
            d = row_to_dict(row)
            return TicketDraftResult(
                ticket_id=d["ticket_id"],
                created=True,
                status=d["status"],
                idempotency_key=key,
                order_id=d["order_id"],
                amount=d["amount"],
                currency=d["currency"],
            )

        # 冲突（已有同幂等键工单）：读回已有工单返回 created=False
        existing = row_to_dict(conn.execute("SELECT * FROM tickets WHERE idempotency_key = ?", (key,)).fetchone())
        return TicketDraftResult(
            ticket_id=existing["ticket_id"],
            created=False,
            status=existing["status"],
            idempotency_key=key,
            order_id=existing["order_id"],
            amount=existing["amount"],
            currency=existing["currency"],
        )
