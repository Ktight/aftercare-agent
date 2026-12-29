"""本地 JWT 身份认证与 FastAPI 依赖（为后续对接企业 SSO 预留同一 AccessContext 出口）。"""
import hashlib
import hmac
import os
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from aftercare.infra.db import get_conn
from aftercare.infra.settings import Settings, get_settings
from aftercare.schemas.security import AccessContext

bearer_scheme = HTTPBearer(auto_error=False)


class TokenUser(BaseModel):
    user_id: str
    username: str
    role: str
    dept: str
    clearance: int


def hash_password(password: str, salt: str | None = None) -> str:
    """PBKDF2-SHA256 密码哈希（格式：salt$hash_hex）。"""
    salt = salt or os.urandom(16).hex()
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000).hex()
    return f"{salt}${digest}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt, expected = stored.split("$", 1)
    except ValueError:
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000).hex()
    return hmac.compare_digest(digest, expected)


def create_access_token(user: TokenUser, settings: Settings | None = None) -> str:
    settings = settings or get_settings()
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user.user_id,
        "username": user.username,
        "role": user.role,
        "dept": user.dept,
        "clearance": user.clearance,
        "tenant_id": "local",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=settings.auth_token_ttl_minutes)).timestamp()),
    }
    return jwt.encode(payload, settings.auth_secret_key, algorithm="HS256")


def decode_access_token(token: str, settings: Settings | None = None) -> AccessContext:
    settings = settings or get_settings()
    try:
        payload = jwt.decode(token, settings.auth_secret_key, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="登录凭证无效或已过期，请重新登录")
    try:
        return AccessContext(
            user_id=str(payload["sub"]),
            username=str(payload.get("username", payload["sub"])),
            role=str(payload["role"]),
            dept=str(payload["dept"]),
            clearance=int(payload["clearance"]),
            tenant_id=str(payload.get("tenant_id", "local")),
        )
    except (KeyError, TypeError, ValueError) as e:
        raise HTTPException(status_code=401, detail="登录凭证无效或已过期，请重新登录") from e


def get_current_access(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> AccessContext:
    """FastAPI 依赖：验证 JWT 后刷新数据库身份，禁用用户与角色变更立即生效。"""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(status_code=401, detail="缺少登录凭证，请先登录")
    access = decode_access_token(credentials.credentials)
    container = getattr(request.app.state, "container", None)
    if container is None:
        return access
    with get_conn(container.db_path) as conn:
        row = conn.execute("SELECT user_id, username, role, dept, clearance FROM users WHERE user_id = ?", (access.user_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=401, detail="账号已禁用或不存在，请重新登录")
    return AccessContext(
        user_id=row["user_id"], username=row["username"], role=row["role"],
        dept=row["dept"], clearance=int(row["clearance"]), tenant_id=access.tenant_id,
    )


def get_token_user_from_row(row) -> TokenUser:
    return TokenUser(
        user_id=row["user_id"],
        username=row["username"],
        role=row["role"],
        dept=row["dept"],
        clearance=int(row["clearance"]),
    )
