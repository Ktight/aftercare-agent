"""DeepSeek 官方余额查询与 Token 费用估算（Decimal 高精度计算，绝不打印或落盘 API key）。

官方依据（2026-12-25 核对 api-docs.deepseek.com）：
- 查询余额接口：GET https://api.deepseek.com/user/balance，返回 total_balance / granted_balance / topped_up_balance（字符串）。
- 扣费规则：充值余额与赠送余额同时存在时优先扣减赠送余额。
- deepseek-flash 单价（每百万 tokens，人民币）：
  缓存命中输入：空闲 0.02 / 高峰 0.04
  缓存未命中输入：空闲 1.00 / 高峰 2.00
  输出：空闲 4.00 / 高峰 8.00
  高峰时段：北京时间周一至周五（不含中国法定节假日）09:00-12:00、14:00-18:00。
"""
import json
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

# 每百万 tokens 人民币单价：(高峰缓存命中, 高峰未命中, 高峰输出, 空闲缓存命中, 空闲未命中, 空闲输出)
PRICE_TABLE_PER_1M_CNY: dict[str, tuple[str, str, str, str, str, str]] = {
    "deepseek-flash": ("0.04", "2.0", "8.0", "0.02", "1.0", "4.0"),
    "deepseek-v4-pro": ("0.30", "9.0", "27.0", "0.15", "4.5", "13.5"),
    # 旧别名按官方历史映射走 Flash 费率估算，实际以其路由到的后端模型结算价为准
    "deepseek-chat": ("0.04", "2.0", "8.0", "0.02", "1.0", "4.0"),
}

MILLION = Decimal(1_000_000)


def fetch_deepseek_balance(base_url: str, api_key: str, timeout: float = 20.0) -> dict[str, Any]:
    """调用 DeepSeek 官方 /user/balance 接口。

    安全约束：仅允许向 deepseek.com 官方域名发送 Authorization 头，防止误配 base_url 泄露 key。
    """
    parsed = urllib.parse.urlparse(base_url)
    host = (parsed.hostname or "").lower()
    if host != "api.deepseek.com" and not host.endswith(".api.deepseek.com"):
        raise PermissionError(f"出于密钥安全考虑，余额查询仅允许向 DeepSeek 官方接口发送 key，当前 host={host} 被拒绝")
    url = "https://api.deepseek.com/user/balance"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def summarize_balance(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """提取各币种精确 Decimal 余额，避免浮点精度丢失。"""
    out: list[dict[str, Any]] = []
    for row in payload.get("balance_infos") or []:
        out.append({
            "currency": str(row.get("currency", "CNY")),
            "total": Decimal(str(row.get("total_balance", "0"))),
            "granted": Decimal(str(row.get("granted_balance", "0"))),
            "topped_up": Decimal(str(row.get("topped_up_balance", "0"))),
        })
    return out


def is_peak_now(now_bj: datetime | None = None) -> bool:
    """按官方高峰时段规则判断是否处于高峰（无法内置全年法定节假日表，法定节假日请自行对照官方价格页）。"""
    if now_bj is None:
        now_bj = datetime.now(timezone(timedelta(hours=8)))
    if now_bj.weekday() >= 5:
        return False
    mins = now_bj.hour * 60 + now_bj.minute
    return (9 * 60 <= mins < 12 * 60) or (14 * 60 <= mins < 18 * 60)


def estimate_cost_cny(model: str, usage: dict[str, int], peak: bool | None = None) -> dict[str, Any]:
    """按缓存命中、缓存未命中、输出三段 Token 分别计价并求和（单位：人民币元）。"""
    if peak is None:
        peak = is_peak_now()
    rates = PRICE_TABLE_PER_1M_CNY.get(model.lower())
    if rates is None:
        return {"supported": False, "model": model, "note": f"模型 {model} 暂无内置官方单价表，请前往官方价格页核对"}
    p_hit, p_miss, p_out, o_hit, o_miss, o_out = [Decimal(x) for x in rates]
    hit_price = p_hit if peak else o_hit
    miss_price = p_miss if peak else o_miss
    out_price = p_out if peak else o_out

    inp_total = int(usage.get("input_tokens", 0))
    hit_tokens = int(usage.get("cache_read_tokens", usage.get("cache_hit_tokens", 0)))
    hit_tokens = min(hit_tokens, inp_total)
    miss_tokens = int(usage.get("cache_miss_tokens", max(inp_total - hit_tokens, 0)))
    out_tokens = int(usage.get("output_tokens", 0))

    hit_cost = Decimal(hit_tokens) / MILLION * hit_price
    miss_cost = Decimal(miss_tokens) / MILLION * miss_price
    out_cost = Decimal(out_tokens) / MILLION * out_price
    total_cost = (hit_cost + miss_cost + out_cost).quantize(Decimal("0.00000001"))
    return {
        "supported": True,
        "currency": "CNY",
        "period": "高峰时段" if peak else "空闲时段",
        "hit_price_per_1m": str(hit_price),
        "miss_price_per_1m": str(miss_price),
        "out_price_per_1m": str(out_price),
        "hit_tokens": hit_tokens,
        "miss_tokens": miss_tokens,
        "output_tokens": out_tokens,
        "input_tokens": inp_total,
        "total_tokens": int(usage.get("total_tokens", inp_total + out_tokens)),
        "total_cost_cny": str(total_cost),
    }
