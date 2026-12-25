"""工具入参/返回模型与退款计算结果契约。"""
from pydantic import BaseModel, Field

from aftercare.schemas.common import Site


class QueryOrderArgs(BaseModel):
    order_id: str = Field(min_length=1, max_length=32, description="订单号，例如 O-US-001")
    site: Site | None = Field(default=None, description="可选站点提示")


class QueryProductArgs(BaseModel):
    sku: str = Field(min_length=1, max_length=64, description="商品 SKU 编码")


class RefundCalcResult(BaseModel):
    """退款规则引擎双视图结果：数值供程序校验，事实摘要句供模型转述。"""

    found_order: bool = True
    eligible: bool
    refund_amount: str = Field(description="两位小数字符串，避免浮点误差")
    currency: str = "USD"
    days_since_delivery: int | None = None
    return_window_days: int | None = None
    reasons: list[str] = Field(default_factory=list)
    explanation_brief: str = Field(default="", description="Python 模板生成的无歧义事实摘要，供模型转述")


class TicketDraftResult(BaseModel):
    ticket_id: str | None = None
    created: bool = False
    status: str = "PENDING_EXECUTION"
    idempotency_key: str = ""
    order_id: str = ""
    amount: str = "0.00"
    currency: str = "USD"
    error: str | None = None
