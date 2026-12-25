"""工具白名单边界、工单幂等落库与评测指标公式测试。"""
import inspect

from aftercare.eval.metrics import hit_rate_at_k, mrr_at_k, recall_at_k
from aftercare.infra.db import get_conn
from aftercare.tools.order import query_order
from aftercare.tools.product import query_product_sku
from aftercare.tools.registry import MODEL_TOOLS
from aftercare.tools.ticket import create_aftersale_ticket


def test_write_tool_never_exposed_to_model():
    names = {t.name for t in MODEL_TOOLS}
    assert names == {"query_order", "query_product_sku"}
    assert "create_aftersale_ticket" not in names
    # 写工单函数签名不接受外部传入金额，金额只能由内部规则引擎重算
    sig = inspect.signature(create_aftersale_ticket)
    assert "amount" not in sig.parameters
    assert "refund_amount" not in sig.parameters


def test_readonly_tools_do_not_write_tickets(db_path):
    r1 = query_order.invoke({"order_id": "O-US-001"}, config={"configurable": {"db_path": db_path, "as_of_date": "2026-12-24"}})
    assert r1["found"] is True and r1["site"] == "US" and r1["days_since_delivery"] == 10
    r2 = query_order.invoke({"order_id": "O-US-404"}, config={"configurable": {"db_path": db_path}})
    assert r2["found"] is False

    r3 = query_product_sku.invoke({"sku": "SKU-VC500"}, config={"configurable": {"db_path": db_path}})
    assert r3["found"] is True and "维生素C" in "".join(r3["ingredients"])

    with get_conn(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 0


def test_ticket_idempotency_and_server_recomputed_amount(db_path):
    common = dict(
        thread_id="th-idem-1", initiator_user_id="u-alice", order_id="o-us-001",
        action_type="CREATE_REFUND_TICKET", reviewer_id="u-boss",
        review_comment="ok", approved_text="草稿", draft_text="草稿", as_of_date="2026-12-24",
        db_path=db_path,
    )
    t1 = create_aftersale_ticket(**common)
    t2 = create_aftersale_ticket(**common)
    assert t1.created is True and t1.status == "PENDING_EXECUTION"
    assert t2.created is False and t2.ticket_id == t1.ticket_id
    assert t1.amount == "34.99" and t1.currency == "USD"
    assert t1.order_id == "O-US-001"  # 统一大写归一

    with get_conn(db_path) as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM tickets WHERE thread_id = 'th-idem-1'").fetchone()[0]
    assert cnt == 1

    # 订单不存在时直接失败，绝不落库
    bad = create_aftersale_ticket(**dict(common, thread_id="th-idem-bad", order_id="O-US-999"))
    assert bad.created is False and bad.status == "FAILED"


def test_metrics_pure_functions_hand_calculated():
    rel = ["a", "b"]
    assert recall_at_k(["x", "a", "b"], rel, k=2) == 0.5
    assert recall_at_k(["a", "b"], rel, k=2) == 1.0
    assert recall_at_k(["x", "y"], rel, k=5) == 0.0
    assert hit_rate_at_k(["x", "b"], rel, k=2) == 1.0
    assert hit_rate_at_k(["x", "y"], rel, k=2) == 0.0
    assert mrr_at_k(["x", "b", "a"], rel, k=3) == 0.5
    assert mrr_at_k(["a", "b"], rel, k=2) == 1.0
    assert mrr_at_k(["x", "y"], rel, k=2) == 0.0
