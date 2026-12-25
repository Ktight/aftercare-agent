"""飞书 v3 PKCE 与企微 OAuth SSO 离线安全测试（mock HTTP，不发真实请求、不需要真实 App Secret）。"""
import io
import json
import urllib.error
import urllib.parse

import pytest
from fastapi.testclient import TestClient

from aftercare.infra.db import get_conn
from aftercare.infra.oauth_sso import (
    authenticate_sso_user,
    build_authorize_url,
    exchange_code_for_profile,
)
from aftercare.infra.settings import settings_without_env_cache


def _settings(**kw):
    base = dict(
        feishu_app_id="cli_test123456",
        feishu_app_secret="FEISHU_SECRET_TOP_SECRET_999",
        feishu_redirect_uri="http://localhost:8000/api/auth/feishu/callback",
        wecom_corpid="wwtestcorp123",
        wecom_secret="WECOM_SECRET_TOP_SECRET_888",
        wecom_agentid="1000002",
        wecom_redirect_uri="http://localhost:8000/api/auth/wecom/callback",
        db_backend="sqlite",
    )
    base.update(kw)
    return settings_without_env_cache(**base)


class _FakeHTTPResp:
    def __init__(self, payload: dict):
        self.payload = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self.payload


def test_feishu_authorize_url_uses_v3_pkce_and_never_exposes_secret():
    st = _settings()
    url, state = build_authorize_url("feishu", st)
    parsed = urllib.parse.urlparse(url)
    q = urllib.parse.parse_qs(parsed.query)
    assert parsed.scheme == "https" and parsed.netloc == "accounts.feishu.cn"
    assert parsed.path == "/open-apis/authen/v1/authorize"
    assert q["client_id"] == ["cli_test123456"]
    assert q["response_type"] == ["code"]
    assert q["redirect_uri"] == [st.feishu_redirect_uri]
    assert q["state"] == [state]
    assert q["code_challenge_method"] == ["S256"] and len(q["code_challenge"][0]) > 20
    assert "scope" not in q  # 未显式配置 scope 时不拼，防 20027
    assert st.feishu_app_secret not in url


def test_csrf_state_mismatch_and_replay_are_blocked(monkeypatch):
    st = _settings()
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda req, timeout=15: _FakeHTTPResp({"code": 0, "access_token": "u-tok"}),
    )
    # 伪造 state -> 拒绝，且不发出换 token 请求
    with pytest.raises(PermissionError):
        exchange_code_for_profile("feishu", "code-1", "forged-state", st)

    # 正常 state 第一次通过、第二次重放必须失败（state 一次性消费）
    _u, state = build_authorize_url("feishu", st)

    def fake_open(req, timeout=15):
        if req.full_url.endswith("/oauth/v3/token"):
            return _FakeHTTPResp({"code": 0, "access_token": "u-tok-123"})
        return _FakeHTTPResp({"code": 0, "data": {"union_id": "union-1", "open_id": "ou-1", "name": "小明"}})

    monkeypatch.setattr("urllib.request.urlopen", fake_open)
    p1 = exchange_code_for_profile("feishu", "code-abc", state, st)
    assert p1["subject"] == "union-1"
    with pytest.raises(PermissionError):
        exchange_code_for_profile("feishu", "code-abc", state, st)


def test_feishu_new_user_gets_least_privilege_and_local_role_binding_wins(tmp_path, monkeypatch):
    st = _settings()
    db = tmp_path / "sso.db"
    from aftercare.infra.db import init_tables
    init_tables(str(db))

    def fake_open(req, timeout=15):
        if req.full_url.endswith("/oauth/v3/token"):
            return _FakeHTTPResp({"code": 0, "access_token": "u-tok-123"})
        return _FakeHTTPResp({"code": 0, "data": {"union_id": "union-boss-name", "open_id": "ou-9", "name": "老板主管"}})

    monkeypatch.setattr("urllib.request.urlopen", fake_open)

    # 第一次飞书扫码：昵称虽然叫「老板主管」，本地新建用户固定最小权限（agent_staff + clearance=0）
    _u, s1 = build_authorize_url("feishu", st)
    u1 = authenticate_sso_user("feishu", "code1", s1, st, db_path=str(db))
    assert u1.role == "agent_staff" and u1.clearance == 0 and u1.dept == "service"

    # 本地管理员把该用户提权为主管 reviewer（角色只认本地 users 表，不认飞书昵称/身份本身）
    with get_conn(str(db)) as conn:
        conn.execute("UPDATE users SET role = 'reviewer', clearance = 2 WHERE user_id = ?", (u1.user_id,))

    _u, s2 = build_authorize_url("feishu", st)
    u2 = authenticate_sso_user("feishu", "code2", s2, st, db_path=str(db))
    assert u2.user_id == u1.user_id and u2.role == "reviewer" and u2.clearance == 2


def test_secret_never_leaks_on_http_errors(monkeypatch):
    st = _settings()
    # 飞书 POST 失败：异常消息不含 client_secret
    def raise_feishu_err(req, timeout=15):
        raise urllib.error.HTTPError("https://accounts.feishu.cn/oauth/v3/token", 400, "Bad", {}, io.BytesIO(b'{"code":20002,"msg":"invalid client_secret"}'))

    monkeypatch.setattr("urllib.request.urlopen", raise_feishu_err)
    _u, state = build_authorize_url("feishu", st)
    with pytest.raises(RuntimeError) as ei:
        exchange_code_for_profile("feishu", "code1", state, st)
    assert st.feishu_app_secret not in str(ei.value)

    # 企微 GET URL 里带 corpsecret，网络异常时绝不能让带 secret 的 URL 出现在异常消息里
    def raise_wecom_err(req, timeout=15):
        raise OSError(f"connection failed to {req.full_url} with secret {st.wecom_secret}")

    monkeypatch.setattr("urllib.request.urlopen", raise_wecom_err)
    _u, state_w = build_authorize_url("wecom", st)
    with pytest.raises(RuntimeError) as ei2:
        exchange_code_for_profile("wecom", "code2", state_w, st)
    assert st.wecom_secret not in str(ei2.value)


def test_wecom_login_and_non_corp_user_rejected(tmp_path, monkeypatch):
    st = _settings()
    db = tmp_path / "wecom.db"
    from aftercare.infra.db import init_tables
    init_tables(str(db))

    mode = {"member": True}

    def fake_open(req, timeout=15):
        if "gettoken" in req.full_url:
            return _FakeHTTPResp({"errcode": 0, "access_token": "at-wecom"})
        if mode["member"]:
            return _FakeHTTPResp({"errcode": 0, "userid": "ZhangSan"})
        # 非本企业成员企微返回 openid 而无 userid
        return _FakeHTTPResp({"errcode": 0, "openid": "external-openid"})

    monkeypatch.setattr("urllib.request.urlopen", fake_open)
    _u, s1 = build_authorize_url("wecom", st)
    u = authenticate_sso_user("wecom", "c1", s1, st, db_path=str(db))
    assert u.role == "agent_staff" and u.clearance == 0

    mode["member"] = False
    _u, s2 = build_authorize_url("wecom", st)
    with pytest.raises(RuntimeError, match="本企业成员"):
        authenticate_sso_user("wecom", "c2", s2, st, db_path=str(db))


def test_sso_http_endpoints_providers_login_and_callback(tmp_path, monkeypatch):
    st = settings_without_env_cache(
        app_mode="mock", embedding_provider="mock_hash", vector_store_backend="sqlite",
        auth_secret_key="pytest-secret-key-32-bytes-minimum-length!",
        feishu_app_id="cli_route_test", feishu_app_secret="ROUTE_SECRET_777",
        feishu_redirect_uri="http://localhost:8000/api/auth/feishu/callback",
        wecom_corpid="", wecom_secret="",
    )
    from aftercare.api.deps import AppContainer
    from aftercare.api.main import app

    app.state.container = AppContainer(settings=st, db_path=str(tmp_path / "r.db"), checkpoint_path=str(tmp_path / "cp.db"))
    client = TestClient(app, raise_server_exceptions=False)

    r = client.get("/api/auth/sso/providers")
    assert r.status_code == 200 and r.json() == {"feishu": True, "wecom": False}
    assert "ROUTE_SECRET_777" not in r.text

    rl = client.get("/api/auth/feishu/login", follow_redirects=False)
    assert rl.status_code == 302
    loc = rl.headers["location"]
    assert loc.startswith("https://accounts.feishu.cn/open-apis/authen/v1/authorize?")
    assert "ROUTE_SECRET_777" not in loc

    # 未配置企微时登录直接 400 提示配置缺失（不会跳坏链接）
    assert client.get("/api/auth/wecom/login", follow_redirects=False).status_code == 400

    # 坏 state 回调返回 403 HTML 安全提示且不含 secret
    rc = client.get("/api/auth/feishu/callback?code=abc&state=forged_state_123")
    assert rc.status_code == 403
    assert "ROUTE_SECRET_777" not in rc.text
