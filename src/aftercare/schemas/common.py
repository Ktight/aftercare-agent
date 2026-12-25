"""共享枚举与常量定义（Mock 与真实路径共用，禁止在别处另写枚举映射）。"""
from typing import Literal

Site = Literal["US", "EU", "UK"]
DocSite = Literal["US", "EU", "UK", "ALL"]
DocType = Literal["policy", "ingredient", "faq", "sop"]
IntentType = Literal["order_aftersale", "policy_question", "ingredient_question", "mixed"]

UnderlyingNeed = Literal[
    "KNOW_RULE",
    "GET_MONEY_BACK",
    "NEED_SPEED",
    "VERIFY_INGREDIENT",
    "NEED_SAFETY",
    "GENERAL",
]

ActionType = Literal["REPLY_ONLY", "CREATE_REFUND_TICKET", "CREATE_CANCEL_TICKET"]
RiskLevel = Literal["low", "high"]
ApprovalStatus = Literal["not_required", "pending", "approved", "rejected"]
PlaybookType = Literal["SAFE_FIXED", "CONDITIONAL_GUIDE", "FACT_WITH_CARE", "DIRECT_CLEAR"]
UserRole = Literal["agent_staff", "reviewer", "finance_mgr"]

CLASSIFICATION_PUBLIC = 0
CLASSIFICATION_INTERNAL = 1
CLASSIFICATION_RESTRICTED = 2
