"""退款规则引擎边界与规则表/政策文档一致性测试。"""
from aftercare.infra.db import get_conn, row_to_dict
from aftercare.infra.settings import PROJECT_ROOT
from aftercare.tools.policy_rules import RETURN_WINDOW_DAYS
from aftercare.tools.refund import can_cancel_order, compute_refund


def _order(order_id: str, db_path: str) -> dict:
    with get_conn(db_path) as conn:
        return row_to_dict(conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone())


def test_us_refund_in_window_and_amount_uses_paid_after_discount(db_path):
    r = compute_refund(_order("O-US-001", db_path), "2026-12-24")
    assert r.eligible is True
    assert r.days_since_delivery == 10
    assert r.return_window_days == 30
    assert r.refund_amount == "34.99"  # 39.99 - 5.00 优惠分摊后的实付，而非标价
    assert r.currency == "USD"
    assert "34.99" in r.explanation_brief and "10" in r.explanation_brief


def test_eu_boundary_day14_eligible_day15_not_eligible(db_path):
    r14 = compute_refund(_order("O-EU-001", db_path), "2026-12-24")
    assert r14.days_since_delivery == 14
    assert r14.eligible is True
    assert r14.refund_amount == "31.20"
    assert r14.currency == "EUR"

    r15 = compute_refund(_order("O-EU-002", db_path), "2026-12-24")
    assert r15.days_since_delivery == 15
    assert r15.eligible is False
    assert r15.refund_amount == "0.00"


def test_uk_window_28_days_exceeded(db_path):
    r = compute_refund(_order("O-UK-001", db_path), "2026-12-24")
    assert r.return_window_days == 28
    assert r.days_since_delivery == 40
    assert r.eligible is False
    assert "40" in r.explanation_brief and "12" in r.explanation_brief


def test_terminal_status_cannot_be_refunded_twice(db_path):
    for status in ("CANCELLED", "REFUNDED"):
        fake = {
            "order_id": "O-US-999", "site": "US", "status": status,
            "delivered_date": "2026-12-20", "paid_amount": "50.00", "currency": "USD",
        }
        r = compute_refund(fake, "2026-12-24")
        assert r.eligible is False and r.refund_amount == "0.00"
        assert "不可重复" in r.explanation_brief


def test_unshipped_can_cancel_but_not_delivered_refund(db_path):
    o = _order("O-US-003", db_path)
    assert o["status"] == "UNSHIPPED"
    assert can_cancel_order(o) is True
    r = compute_refund(o, "2026-12-24")
    assert r.eligible is False
    assert "取消订单" in r.explanation_brief


def test_shipped_not_cancellable_and_not_refundable(db_path):
    o = _order("O-UK-002", db_path)
    assert can_cancel_order(o) is False
    assert compute_refund(o, "2026-12-24").eligible is False


def test_nonexistent_order_and_future_delivery_date():
    rn = compute_refund(None, "2026-12-24")
    assert rn.found_order is False and rn.eligible is False and rn.refund_amount == "0.00"

    future = {"order_id": "O-US-777", "site": "US", "status": "DELIVERED", "delivered_date": "2026-12-30", "paid_amount": "20.00"}
    rf = compute_refund(future, "2026-12-24")
    assert rf.eligible is False and "异常" in rf.explanation_brief


def test_decimal_no_float_precision_error():
    o = {"order_id": "O-US-888", "site": "US", "status": "DELIVERED", "delivered_date": "2026-12-20", "paid_amount": "19.999", "currency": "USD"}
    r = compute_refund(o, "2026-12-24")
    assert r.refund_amount == "20.00"  # Decimal quantize，不会出现 19.9989999999


def test_rule_table_matches_policy_corpus_numbers():
    """防止代码规则表与知识库政策文档数值不一致（双源漂移守护）。"""
    corpus = PROJECT_ROOT / "data" / "corpus"
    us_txt = (corpus / "policy_us_returns.md").read_text(encoding="utf-8")
    eu_txt = (corpus / "policy_eu_returns.md").read_text(encoding="utf-8")
    uk_txt = (corpus / "policy_uk_returns.md").read_text(encoding="utf-8")
    assert RETURN_WINDOW_DAYS["US"] == 30 and str(RETURN_WINDOW_DAYS["US"]) in us_txt
    assert RETURN_WINDOW_DAYS["EU"] == 14 and str(RETURN_WINDOW_DAYS["EU"]) in eu_txt
    assert RETURN_WINDOW_DAYS["UK"] == 28 and str(RETURN_WINDOW_DAYS["UK"]) in uk_txt
