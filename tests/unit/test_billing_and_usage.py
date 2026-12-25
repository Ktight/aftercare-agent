"""费用估算、精确余额差值、余额接口安全约束与 Token 用量解析测试（零外网、零 key）。"""
from datetime import datetime
from decimal import Decimal

import pytest
from langchain_core.messages import AIMessage

from aftercare.graph.model_adapter import LangChainLiveAdapter
from aftercare.infra import billing


def test_flash_price_estimation_offpeak_and_peak_hand_calc():
    usage = {"input_tokens": 10_000, "cache_read_tokens": 6_000, "cache_miss_tokens": 4_000, "output_tokens": 2_000, "total_tokens": 12_000}
    peak = billing.estimate_cost_cny("deepseek-flash", usage, peak=True)
    # 高峰：命中 6000*0.04/1e6 = 0.00024；未命中 4000*2/1e6 = 0.008；输出 2000*8/1e6 = 0.016；合计 0.02424
    assert Decimal(peak["total_cost_cny"]) == Decimal("0.02424")
    assert peak["period"] == "高峰时段"

    off = billing.estimate_cost_cny("deepseek-flash", usage, peak=False)
    # 空闲减半：命中 0.00012 + 未命中 0.004 + 输出 0.008 = 0.01212
    assert Decimal(off["total_cost_cny"]) == Decimal("0.01212")
    assert off["period"] == "空闲时段"

    tiny = billing.estimate_cost_cny("deepseek-flash", {"input_tokens": 200, "cache_read_tokens": 0, "cache_miss_tokens": 200, "output_tokens": 40}, peak=True)
    assert Decimal(tiny["total_cost_cny"]) < Decimal("0.001"), "两次极短请求都花不到 1 厘钱"


def test_is_peak_time_rules():
    # 2026-12-25 是周五：09:30 高峰，13:00 午休空闲，15:00 高峰，19:00 空闲；周六空闲
    assert billing.is_peak_now(datetime(2026, 12, 25, 9, 30)) is True
    assert billing.is_peak_now(datetime(2026, 12, 25, 13, 0)) is False
    assert billing.is_peak_now(datetime(2026, 12, 25, 15, 0)) is True
    assert billing.is_peak_now(datetime(2026, 12, 25, 19, 0)) is False
    assert billing.is_peak_now(datetime(2026, 12, 26, 10, 0)) is False


def test_summarize_balance_decimal_precision_and_granted_first():
    payload = {
        "is_available": True,
        "balance_infos": [{"currency": "CNY", "total_balance": "10.00412345", "granted_balance": "10.00012345", "topped_up_balance": "0.00400000"}],
    }
    rows = billing.summarize_balance(payload)
    assert rows[0]["total"] == Decimal("10.00412345")
    assert rows[0]["granted"] == Decimal("10.00012345")
    # 差值精确到 8 位小数，不受浮点二进制误差影响
    assert rows[0]["total"] - Decimal("10.00000000") == Decimal("0.00412345")


def test_fetch_balance_rejects_non_official_host(monkeypatch):
    called = []

    def fake_urlopen(req, timeout=20.0):
        called.append(req)
        raise AssertionError("非官方域名绝不应发起带 key 的请求")

    monkeypatch.setattr(billing.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(PermissionError):
        billing.fetch_deepseek_balance("https://evil-proxy.example.com/v1", "sk-secret-should-not-leak")
    assert called == []


def test_fetch_balance_builds_official_request(monkeypatch):
    captured = {}

    class FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"is_available": true, "balance_infos": [{"currency": "CNY", "total_balance": "5.00", "granted_balance": "1.00", "topped_up_balance": "4.00"}]}'

    def fake_urlopen(req, timeout=20.0):
        captured["url"] = req.full_url
        captured["auth"] = req.headers.get("Authorization")
        return FakeResp()

    monkeypatch.setattr(billing.urllib.request, "urlopen", fake_urlopen)
    data = billing.fetch_deepseek_balance("https://api.deepseek.com/v1", "sk-test-key-123")
    assert captured["url"] == "https://api.deepseek.com/user/balance"
    assert captured["auth"] == "Bearer sk-test-key-123"
    assert data["is_available"] is True


def test_live_adapter_record_usage_handles_langchain_and_deepseek_fields():
    ad = LangChainLiveAdapter.__new__(LangChainLiveAdapter)
    ad.call_count = 0
    ad.usage_stats = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "cache_read_tokens": 0, "cache_miss_tokens": 0}
    ad.token_usage = 0

    m1 = AIMessage(content="ok", usage_metadata={"input_tokens": 500, "output_tokens": 100, "total_tokens": 600, "input_token_details": {"cache_read": 320}})
    ad._record_usage(m1)
    # DeepSeek 原生 token_usage 字段路径
    m2 = AIMessage(content="ok", response_metadata={"token_usage": {"prompt_tokens": 400, "completion_tokens": 80, "total_tokens": 480, "prompt_cache_hit_tokens": 200, "prompt_cache_miss_tokens": 200}})
    ad._record_usage(m2)

    s = ad.get_usage_summary()
    assert s["input_tokens"] == 900 and s["output_tokens"] == 180 and s["total_tokens"] == 1080
    assert s["cache_read_tokens"] == 520 and s["cache_miss_tokens"] == 380
    assert ad.token_usage == 1080
