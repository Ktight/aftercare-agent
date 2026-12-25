"""飞书（v3 OAuth + PKCE）与企业微信 OAuth2 扫码登录实现。

安全铁律：
1. state 一次性随机串服务端存储（进程内 TTL 10 分钟，用完即删防重放），回调必须严格比对防 CSRF。
2. 飞书使用标准 OAuth2 + PKCE(S256)：授权端点 https://accounts.feishu.cn/open-apis/authen/v1/authorize，
   令牌端点 https://accounts.feishu.cn/oauth/v3/token（按 2026 官方最新文档，不使用旧 v2 端点）。
3. 第三方身份只证明「你是谁」（飞书 union_id/open_id，企微 userid）；角色、部门、密级一律以本地 users 表绑定记录为准！
   首次扫码自动登记的本地新用户固定为最小权限（agent_staff / clearance=0），绝不因昵称叫「老板」就给主管权限。
4. App Secret / corpsecret 只从环境变量读取，只发往官方服务端接口，绝不返回前端、绝不写日志、绝不落盘。
"""
import base64
import hashlib
import json
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from aftercare.infra.auth import TokenUser, hash_password
from aftercare.infra.db import get_conn
from aftercare.infra.settings import Settings

FEISHU_AUTHORIZE_URL = "https://accounts.feishu.cn/open-apis/authen/v1/authorize"
FEISHU_TOKEN_URL = "https://accounts.feishu.cn/oauth/v3/token"
FEISHU_USER_INFO_URL = "https://open.feishu.cn/open-apis/authen/v1/user_info"
WECOM_QRCONNECT_URL = "https://open.work.weixin.qq.com/wwopen/sso/qrConnect"
WECOM_GETTOKEN_URL = "https://qyapi.weixin.qq.com/cgi-bin/gettoken"
WECOM_GETUSERINFO_URL = "https://qyapi.weixin.qq.com/cgi-bin/auth/getuserinfo"

_STATE_TTL_SECONDS = 600
_STATES: dict[str, dict] = {}
_STATES_LOCK = threading.Lock()


def sso_enabled_providers(settings: Settings) -> dict[str, bool]:
    return {
        "feishu": bool(settings.feishu_app_id.strip() and settings.feishu_app_secret.strip()),
        "wecom": bool(settings.wecom_corpid.strip() and settings.wecom_secret.strip() and settings.wecom_agentid.strip()),
    }


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)  # 64 字符，符合 RFC 7636 43~128 长度要求
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def _cleanup_expired_states(now: float) -> None:
    expired = [k for k, v in _STATES.items() if now - v["created"] > _STATE_TTL_SECONDS]
    for k in expired:
        _STATES.pop(k, None)


def build_authorize_url(provider: str, settings: Settings) -> tuple[str, str]:
    provider = provider.lower()
    now = time.time()
    verifier, challenge = _pkce_pair()
    state = secrets.token_urlsafe(24)

    if provider == "feishu":
        if not (settings.feishu_app_id and settings.feishu_app_secret):
            raise ValueError("飞书 SSO 未配置：请设置环境变量 FEISHU_APP_ID 与 FEISHU_APP_SECRET")
        params = {
            "client_id": settings.feishu_app_id,
            "response_type": "code",
            "redirect_uri": settings.feishu_redirect_uri,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        # 只有显式配置了 FEISHU_SCOPE 才拼 scope，避免传了未在后台申请的权限触发 20027 报错
        if settings.feishu_scope.strip():
            params["scope"] = settings.feishu_scope.strip()
        url = f"{FEISHU_AUTHORIZE_URL}?{urllib.parse.urlencode(params)}"
        redirect_uri = settings.feishu_redirect_uri
    elif provider == "wecom":
        if not (settings.wecom_corpid and settings.wecom_secret and settings.wecom_agentid):
            raise ValueError("企业微信 SSO 未配置：请设置环境变量 WECOM_CORPID、WECOM_SECRET、WECOM_AGENTID")
        params = {
            "appid": settings.wecom_corpid,
            "agentid": settings.wecom_agentid,
            "redirect_uri": settings.wecom_redirect_uri,
            "state": state,
        }
        url = f"{WECOM_QRCONNECT_URL}?{urllib.parse.urlencode(params)}"
        redirect_uri = settings.wecom_redirect_uri
        verifier = ""  # 企微 qrConnect 不使用 PKCE
    else:
        raise ValueError(f"不支持的 SSO 提供方：{provider}")

    with _STATES_LOCK:
        _cleanup_expired_states(now)
        _STATES[state] = {
            "provider": provider,
            "created": now,
            "code_verifier": verifier,
            "redirect_uri": redirect_uri,
        }
    return url, state


def _pop_and_verify_state(state: str, provider: str) -> dict:
    with _STATES_LOCK:
        rec = _STATES.pop(state, None)  # 弹出即消费，同一个 state 不能用第二次（防重放）
    if not rec:
        raise PermissionError("登录状态 state 无效、已过期或已被使用（防 CSRF/重放拦截），请重新发起登录")
    if time.time() - rec["created"] > _STATE_TTL_SECONDS or rec["provider"] != provider.lower():
        raise PermissionError("登录状态 state 已过期或提供方不匹配，请重新发起登录")
    return rec


def _post_json_no_secret_leak(url: str, payload: dict, timeout: float = 15.0) -> dict:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json; charset=utf-8"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        # 不把带 secret 的 payload 或底层 HTTPError 详情往外抛
        raise RuntimeError(f"调用飞书令牌接口失败（{type(e).__name__}）") from None


def _get_json_no_secret_leak(url: str, headers: dict | None = None, timeout: float = 15.0, safe_label: str = "外部身份接口") -> dict:
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        # 读取官方返回的错误码摘要（不含请求 URL 中的 secret）
        code_hint = f"HTTP {e.code}"
        try:
            j = json.loads(e.read().decode("utf-8"))
            code_hint += f", 平台错误码={j.get('code', j.get('errcode', '未知'))}"
        except Exception:
            pass
        raise RuntimeError(f"{safe_label}返回错误（{code_hint}）") from None
    except Exception as e:
        # 尤其防企业微信把含 secret 的 URL 放进错误消息
        raise RuntimeError(f"{safe_label}网络请求失败（{type(e).__name__}）") from None


def exchange_code_for_profile(provider: str, code: str, state: str, settings: Settings) -> dict:
    provider = provider.lower()
    rec = _pop_and_verify_state(state, provider)
    if not code:
        raise ValueError("回调缺少授权码 code（可能取消了授权）")

    if provider == "feishu":
        token_resp = _post_json_no_secret_leak(
            FEISHU_TOKEN_URL,
            {
                "grant_type": "authorization_code",
                "client_id": settings.feishu_app_id,
                "client_secret": settings.feishu_app_secret,
                "code": code,
                "redirect_uri": rec["redirect_uri"],
                "code_verifier": rec["code_verifier"],
            },
        )
        access_token = token_resp.get("access_token") or (token_resp.get("data") or {}).get("access_token")
        if token_resp.get("code") != 0 or not access_token:
            raise RuntimeError(f"飞书换取 user_access_token 失败，平台返回码：{token_resp.get('code', token_resp.get('error', '未知'))}")

        info = _get_json_no_secret_leak(
            FEISHU_USER_INFO_URL,
            headers={"Authorization": f"Bearer {access_token}"},
            safe_label="飞书用户信息接口",
        )
        if info.get("code") != 0:
            raise RuntimeError(f"飞书获取用户信息失败，平台返回码：{info.get('code')}")
        u = info.get("data") or info
        subject = u.get("union_id") or u.get("open_id")
        if not subject:
            raise RuntimeError("飞书用户信息缺少 open_id/union_id，无法绑定本地账号")
        return {"provider": "feishu", "subject": str(subject), "name": str(u.get("name") or "飞书用户")}

    if provider == "wecom":
        token_qs = urllib.parse.urlencode({"corpid": settings.wecom_corpid, "corpsecret": settings.wecom_secret})
        token_resp = _get_json_no_secret_leak(f"{WECOM_GETTOKEN_URL}?{token_qs}", safe_label="企业微信应用凭证接口")
        access_token = token_resp.get("access_token")
        if token_resp.get("errcode") != 0 or not access_token:
            raise RuntimeError(f"企业微信获取 access_token 失败，errcode={token_resp.get('errcode')}（请核对 CORPID/SECRET）")

        ui_qs = urllib.parse.urlencode({"access_token": access_token, "code": code})
        info = _get_json_no_secret_leak(f"{WECOM_GETUSERINFO_URL}?{ui_qs}", safe_label="企业微信登录身份接口")
        userid = info.get("userid")
        if info.get("errcode") != 0 or not userid:
            raise RuntimeError(f"企业微信扫码登录未识别到本企业成员身份，errcode={info.get('errcode')}（注意企微不支持跨企业成员扫码）")
        return {"provider": "wecom", "subject": str(userid), "name": f"企微成员({userid})"}

    raise ValueError(f"不支持的 SSO 提供方：{provider}")


def authenticate_sso_user(
    provider: str,
    code: str,
    state: str,
    settings: Settings,
    db_path=None,
) -> TokenUser:
    """完成 OAuth 校验后，按本地 users 表绑定关系返回 TokenUser（权限完全由本地库决定）。"""
    profile = exchange_code_for_profile(provider, code, state, settings)
    subj = profile["subject"]
    prov = profile["provider"]

    with get_conn(db_path, settings=settings) as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE sso_provider = ? AND sso_subject = ? LIMIT 1",
            (prov, subj),
        ).fetchone()
        if row is not None:
            d = dict(row)
            return TokenUser(
                user_id=str(d["user_id"]), username=str(d["username"]), role=str(d["role"]),
                dept=str(d["dept"]), clearance=int(d["clearance"]),
            )

        # 首次扫码自动建档：最小权限（agent_staff + clearance=0 只读公开文档），需管理员在本地提权
        clean_name = re.sub(r"[^a-zA-Z0-9_一-鿿-]", "", profile["name"])[:10] or "user"
        user_id = f"u-{prov}-{uuid.uuid4().hex[:8]}"
        username = f"{clean_name}_{prov}_{secrets.token_hex(2)}"
        pwd_hash = hash_password(secrets.token_urlsafe(32))  # 随机不可知密码，SSO 用户不依赖密码登录
        role, dept, clearance = "agent_staff", "service", 0
        conn.execute(
            "INSERT INTO users (user_id, username, password_hash, role, dept, clearance, sso_provider, sso_subject) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, username, pwd_hash, role, dept, clearance, prov, subj),
        )
        return TokenUser(user_id=user_id, username=username, role=role, dept=dept, clearance=clearance)
