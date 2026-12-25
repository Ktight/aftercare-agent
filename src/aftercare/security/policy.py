"""统一 ACL 权限规则（向量/SQL 与 BM25 内存共用同一语义，保证预过滤一致）。"""
import json
from datetime import date
from typing import Any

from aftercare.schemas.security import AccessContext


def is_chunk_allowed(
    chunk: dict[str, Any],
    access: AccessContext,
    site: str | None = None,
    as_of_date: str | None = None,
    doc_types: list[str] | None = None,
) -> bool:
    """判断某 chunk 字典对当前用户是否可见（用于 BM25 内存预过滤）。"""
    if chunk.get("tenant_id", "local") != access.tenant_id:
        return False
    if int(chunk.get("classification", 0)) > access.clearance:
        return False
    if chunk.get("status", "active") != "active":
        return False

    allowed_roles = chunk.get("allowed_roles", [])
    if isinstance(allowed_roles, str):
        allowed_roles = json.loads(allowed_roles or "[]")
    if allowed_roles and access.role not in allowed_roles:
        return False

    allowed_depts = chunk.get("allowed_depts", [])
    if isinstance(allowed_depts, str):
        allowed_depts = json.loads(allowed_depts or "[]")
    if allowed_depts and access.dept not in allowed_depts:
        return False

    if site is not None and chunk.get("site") not in (site, "ALL"):
        return False
    if as_of_date is not None and chunk.get("effective_date", "") > as_of_date:
        return False
    if doc_types and chunk.get("doc_type") not in doc_types:
        return False
    return True


def build_sql_where(
    access: AccessContext,
    site: str | None = None,
    as_of_date: str | None = None,
    doc_types: list[str] | None = None,
    use_site_filter: bool = True,
    dialect: str = "sqlite",
) -> tuple[str, list[Any]]:
    """生成与 is_chunk_allowed 语义一致的 SQL WHERE 子句（不含前导 WHERE），实现数据库层预过滤。

    参数 user_roles 来自服务端 access.role，不信前端传参。
    """
    clauses = ["tenant_id = ?"]
    params: list[Any] = [access.tenant_id]

    # 文档状态与密级上限永远强制过滤（与 is_chunk_allowed 完全一致）
    clauses.append("status = 'active'")
    clauses.append("classification <= ?")
    params.append(access.clearance)

    # 角色白名单：空数组表示不限角色；非空需包含 access.role
    if dialect == "postgres":
        clauses.append("(COALESCE(jsonb_array_length(allowed_roles::jsonb), 0) = 0 OR EXISTS (SELECT 1 FROM jsonb_array_elements_text(allowed_roles::jsonb) AS x(val) WHERE x.val = ?))")
    else:
        clauses.append("(json_array_length(allowed_roles) = 0 OR EXISTS (SELECT 1 FROM json_each(allowed_roles) WHERE value = ?))")
    params.append(access.role)

    # 部门白名单：空数组表示不限部门
    if dialect == "postgres":
        clauses.append("(COALESCE(jsonb_array_length(allowed_depts::jsonb), 0) = 0 OR EXISTS (SELECT 1 FROM jsonb_array_elements_text(allowed_depts::jsonb) AS y(val) WHERE y.val = ?))")
    else:
        clauses.append("(json_array_length(allowed_depts) = 0 OR EXISTS (SELECT 1 FROM json_each(allowed_depts) WHERE value = ?))")
    params.append(access.dept)

    if use_site_filter and site is not None:
        clauses.append("(site = ? OR site = 'ALL')")
        params.append(site)
    if as_of_date is not None:
        clauses.append("effective_date <= ?")
        params.append(as_of_date)
    if doc_types:
        placeholders = ",".join("?" for _ in doc_types)
        clauses.append(f"doc_type IN ({placeholders})")
        params.extend(doc_types)

    return " AND ".join(clauses), params


def today_str() -> str:
    return date.today().isoformat()
