"""跨境模拟店铺售后规则参数表（与 data/corpus 政策文档数值保持一致，有一致性测试守护）。"""

RETURN_WINDOW_DAYS: dict[str, int] = {
    "US": 30,
    "EU": 14,
    "UK": 28,
}

# 允许直接申请取消订单的状态（未发货前）
CANCEL_ALLOWED_STATUSES = {"PENDING", "UNSHIPPED"}

# 不可重复退款的终态
NON_REFUNDABLE_STATUSES = {"CANCELLED", "REFUNDED"}

# 已签收可退的状态
DELIVERED_STATUS = "DELIVERED"

SUPPORTED_CURRENCIES = {"US": "USD", "EU": "EUR", "UK": "GBP"}
