"""API 请求响应、LLM 结构化输出与状态消息契约（含入口 422 上限校验）。"""
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from aftercare.schemas.common import (
    ActionType,
    ApprovalStatus,
    IntentType,
    PlaybookType,
    Site,
    UnderlyingNeed,
)

QUICK_TAG_CHOICES = {"退货退款", "取消订单", "成分咨询", "物流破损", "催促进度"}


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class ChatRequest(BaseModel):
    """对话请求：刻意不包含 role / user_id 字段，身份只能来自服务端 token。"""

    model_config = ConfigDict(extra="forbid")

    thread_id: str | None = Field(default=None, min_length=1, max_length=128)
    message: str = Field(min_length=1, max_length=4000, description="顾客原话或咨询内容")
    quick_tags: list[str] = Field(default_factory=list, max_length=5, description="可选快捷诉求标签")

    @field_validator("message")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("消息内容不能为纯空白字符")
        return v.strip()

    @field_validator("quick_tags")
    @classmethod
    def _check_tags(cls, tags: list[str]) -> list[str]:
        for t in tags:
            if t not in QUICK_TAG_CHOICES:
                raise ValueError(f"不支持的快捷标签：{t}")
        return tags


class ResumeRequest(BaseModel):
    """审批恢复请求：审批人身份从服务端 token 获取，禁止客户端自报 reviewer_id。"""

    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject"]
    comment: str = Field(default="", max_length=500)


class RetrievalDebugRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=500)
    site: Site | None = None
    top_k: int = Field(default=10, ge=1, le=50)
    top_n: int = Field(default=5, ge=1, le=20)
    rerank: bool = True


class ParsedRequest(BaseModel):
    intent: IntentType = "policy_question"
    order_id: str | None = None
    site: Site | None = None
    needs_order: bool = False
    underlying_need: UnderlyingNeed = "GENERAL"


class GenerateOutput(BaseModel):
    answer: str = Field(min_length=1, max_length=4000)
    source_tags: list[str] = Field(default_factory=list)
    action_type: ActionType = "REPLY_ONLY"
    action_summary: str = ""


class RewriteOutput(BaseModel):
    query: str = Field(min_length=1, max_length=500)


class FinalResponse(BaseModel):
    thread_id: str
    status: Literal["completed", "waiting_approval", "clarifying"]
    answer: str = ""
    draft_text: str = ""
    approved_text: str = ""
    citations: list[dict] = Field(default_factory=list)
    facts_summary: dict | None = None
    proposed_action: dict | None = None
    approval_status: ApprovalStatus = "not_required"
    review: dict | None = None
    ticket: dict | None = None
    playbook_type: PlaybookType = "DIRECT_CLEAR"
    meta: dict = Field(default_factory=dict)


ORDER_ID_REGEX = re.compile(r"\bO-[A-Z]{2}-\d{3,5}\b")
