"""权限上下文与访问控制数据模型（身份只来自服务端 token 解析）。"""
from pydantic import BaseModel, ConfigDict, Field


class AccessContext(BaseModel):
    """服务端验证登录 token 后构造的不可变权限上下文。"""

    model_config = ConfigDict(frozen=True)

    user_id: str
    username: str
    role: str = Field(description="角色：agent_staff / reviewer / finance_mgr")
    dept: str = Field(description="所属部门，如 service / finance")
    clearance: int = Field(ge=0, le=2, description="最高可读密级：0=L0, 1=L1, 2=L2")
    tenant_id: str = "local"


class ChunkACL(BaseModel):
    """每个知识切片携带的访问控制标签。"""

    tenant_id: str = "local"
    classification: int = Field(default=0, ge=0, le=2)
    allowed_roles: list[str] = Field(default_factory=list, description="空列表表示不限角色")
    allowed_depts: list[str] = Field(default_factory=list, description="空列表表示不限部门")
