"""退款资格与金额规则引擎（纯函数，Decimal 精确计算，双视图输出）。

模型绝不参与天数与金额计算，只负责解释本模块生成的结果。
"""
from datetime import date
from decimal import Decimal

from aftercare.schemas.tools import RefundCalcResult
from aftercare.tools.policy_rules import (
    CANCEL_ALLOWED_STATUSES,
    DELIVERED_STATUS,
    NON_REFUNDABLE_STATUSES,
    RETURN_WINDOW_DAYS,
)


def _money(val) -> str:
    return format(Decimal(str(val)).quantize(Decimal("0.01")), ".2f")


def can_cancel_order(order_row: dict | None) -> bool:
    if not order_row:
        return False
    return order_row.get("status") in CANCEL_ALLOWED_STATUSES


def compute_refund(order_row: dict | None, as_of_date: str) -> RefundCalcResult:
    """计算退款资格与整单可退金额（首版按整单实付口径，部分退诉求转人工说明）。"""
    ref_date = date.fromisoformat(as_of_date)
    if not order_row:
        return RefundCalcResult(
            found_order=False,
            eligible=False,
            refund_amount="0.00",
            reasons=["订单不存在"],
            explanation_brief="系统中未找到该订单号对应的订单记录，无法计算退款金额，请先核对订单号。",
        )

    currency = order_row.get("currency") or "USD"
    paid = _money(order_row.get("paid_amount", "0"))
    status = order_row.get("status", "")
    site = order_row.get("site", "US")
    order_id = order_row.get("order_id", "")
    window = RETURN_WINDOW_DAYS.get(site)

    if status in NON_REFUNDABLE_STATUSES:
        label = "已取消" if status == "CANCELLED" else "已退款"
        brief = f"订单 {order_id} 当前状态为「{label}」，不可重复申请退款。"
        return RefundCalcResult(
            eligible=False,
            refund_amount="0.00",
            currency=currency,
            return_window_days=window,
            reasons=[f"订单状态为 {label}，不可重复退款"],
            explanation_brief=brief,
        )

    if status != DELIVERED_STATUS or not order_row.get("delivered_date"):
        status_cn = {
            "PENDING": "待付款",
            "UNSHIPPED": "已付款未发货",
            "SHIPPED": "运输中未签收",
        }.get(status, status)
        extra = "，因尚未发货可优先申请取消订单" if status in CANCEL_ALLOWED_STATUSES else ""
        brief = (
            f"订单 {order_id} 当前状态为「{status_cn}」，尚未进入签收后的退货窗口"
            f"（该站点退货窗口为签收后 {window} 天）{extra}。目前不能直接按已签收退货计算退款。"
        )
        return RefundCalcResult(
            eligible=False,
            refund_amount="0.00",
            currency=currency,
            return_window_days=window,
            reasons=[f"订单当前为「{status_cn}」，尚未满足已签收退货条件"],
            explanation_brief=brief,
        )

    deliv = date.fromisoformat(order_row["delivered_date"])
    days = (ref_date - deliv).days
    if window is None:
        brief = f"订单 {order_id} 所属站点 {site} 未配置退货窗口规则，建议转人工核实。"
        return RefundCalcResult(
            eligible=False,
            refund_amount="0.00",
            currency=currency,
            days_since_delivery=days,
            reasons=["站点退货规则未配置"],
            explanation_brief=brief,
        )

    if days < 0:
        brief = f"订单 {order_id} 的签收日期 {order_row['delivered_date']} 晚于当前参考日期 {as_of_date}，日期数据异常，建议转人工核对。"
        return RefundCalcResult(
            eligible=False,
            refund_amount="0.00",
            currency=currency,
            days_since_delivery=days,
            return_window_days=window,
            reasons=["签收日期晚于参考日期，数据异常"],
            explanation_brief=brief,
        )

    if days <= window:
        brief = (
            f"订单 {order_id} 属于 {site} 站，于 {order_row['delivered_date']} 签收，截至 {as_of_date} 已签收 {days} 天，"
            f"在 {site} 站 {window} 天退货窗口内（含第 {window} 天当天）；该单整单实付 {paid} {currency}（已扣除优惠分摊），"
            f"按整单规则可退金额为 {paid} {currency}。最终退款需提交售后工单并经人工审批。"
        )
        return RefundCalcResult(
            eligible=True,
            refund_amount=paid,
            currency=currency,
            days_since_delivery=days,
            return_window_days=window,
            reasons=[f"已签收 {days} 天，未超过 {site} 站 {window} 天退货窗口"],
            explanation_brief=brief,
        )

    brief = (
        f"订单 {order_id} 属于 {site} 站，于 {order_row['delivered_date']} 签收，截至 {as_of_date} 已签收 {days} 天，"
        f"已超过 {site} 站 {window} 天无理由退货窗口（超出 {days - window} 天），不满足常规无理由退货条件。"
        f"若存在商品质量问题等特殊情况，需提交主管人工复核，不能承诺退款金额。原单实付 {paid} {currency}。"
    )
    return RefundCalcResult(
        eligible=False,
        refund_amount="0.00",
        currency=currency,
        days_since_delivery=days,
        return_window_days=window,
        reasons=[f"已签收 {days} 天，超过 {site} 站 {window} 天退货窗口（超 {days - window} 天）"],
        explanation_brief=brief,
    )
