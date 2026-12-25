r"""DeepSeek 精确用量与扣费对账工具（默认只发 2 次极短请求，实测预估费用不到 0.1 分钱）。

用法（在设置了 LLM_API_KEY 的终端里运行）：
  PowerShell:
    $env:LLM_API_KEY = "你的key"      # 若当前窗口已设置过可省略
    $env:LLM_BASE_URL = "https://api.deepseek.com"   # 可选，默认就是官方地址
    & "C:\Users\20130\.workbuddy\binaries\python\envs\aftercare\Scripts\python.exe" scripts\deepseek_usage_audit.py

做了什么：
1. 调官方接口 GET https://api.deepseek.com/user/balance 打印调用前精确余额（区分总余额/赠金/充值金）。
2. 发 2 次极短对话请求（max_tokens=50，关闭思考模式，第二、三次提示词前缀相同以观察自动缓存命中）。
3. 从每次 API 响应的 usage 字段读取真实 token 数（含缓存命中/未命中 token），按官方单价折算费用（精确到小数点后 8 位）。
4. 再查余额并与调用前做 Decimal 精确差值；若未立即变化，每 5 秒重查一次最多等约 20 秒，观察平台入账延迟。
"""
import os
import sys
import time
from decimal import Decimal

os.environ.setdefault("APP_MODE", "live")
os.environ.setdefault("EMBEDDING_PROVIDER", "mock_hash")  # 本脚本不建库，不需要向量模型

from aftercare.infra.billing import (
    estimate_cost_cny,
    fetch_deepseek_balance,
    summarize_balance,
)
from aftercare.infra.settings import PROJECT_ROOT, get_settings


def _extract_usage_from_msg(msg) -> dict:
    um = getattr(msg, "usage_metadata", None) or {}
    rm = getattr(msg, "response_metadata", None) or {}
    tu = rm.get("token_usage") or {}
    inp = int(um.get("input_tokens") or tu.get("prompt_tokens") or 0)
    out = int(um.get("output_tokens") or tu.get("completion_tokens") or 0)
    in_details = um.get("input_token_details") or {}
    p_details = tu.get("prompt_tokens_details") or {}
    cache_hit = int(
        in_details.get("cache_read") or tu.get("prompt_cache_hit_tokens") or p_details.get("cached_tokens") or 0
    )
    return {
        "input_tokens": inp,
        "output_tokens": out,
        "total_tokens": int(um.get("total_tokens") or tu.get("total_tokens") or (inp + out)),
        "cache_read_tokens": cache_hit,
        "cache_miss_tokens": int(tu.get("prompt_cache_miss_tokens") or max(inp - cache_hit, 0)),
    }


def _print_balance(label: str, rows: list[dict]) -> None:
    print(f"\n[{label}]")
    if not rows:
        print("  （接口未返回 balance_infos 条目）")
    for r in rows:
        print(
            f"  币种 {r['currency']} | 总可用余额 total_balance = {r['total']} | "
            f"赠送余额 granted_balance = {r['granted']} | 充值余额 topped_up_balance = {r['topped_up']}"
        )


def main() -> int:
    settings = get_settings()
    api_key = os.environ.get("LLM_API_KEY", "").strip() or settings.llm_api_key.strip()
    if not api_key:
        print("未检测到 LLM_API_KEY，未发起任何请求。")
        print('请先在 PowerShell 执行：$env:LLM_API_KEY = "你的DeepSeek key"，再运行本脚本。')
        return 2

    base_url = os.environ.get("LLM_BASE_URL", "https://api.deepseek.com").rstrip("/")
    model = os.environ.get("LLM_MODEL", "deepseek-flash")
    # 若用户环境里 LLM_MODEL 仍是旧别名 deepseek-chat 且未被服务端接受，脚本会给出明确提示
    from langchain_core.messages import HumanMessage, SystemMessage
    from langchain_openai import ChatOpenAI

    llm_kwargs = {
        "model": model,
        "api_key": api_key,
        "base_url": base_url,
        "temperature": 0.2,
        "max_tokens": 50,
        "max_retries": 1,
        "timeout": 30.0,
    }
    if "deepseek" in model.lower() or "deepseek.com" in base_url:
        llm_kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
    llm = ChatOpenAI(**llm_kwargs)

    lines = [
        "# DeepSeek 精确用量与扣费对账单",
        "",
        f"- 模型：`{model}`（已显式设置非思考模式 `thinking.type=disabled`）",
        f"- 接口地址：`{base_url}`（说明：测试过程不会打印或保存 API key）",
        "",
    ]

    try:
        before = summarize_balance(fetch_deepseek_balance(base_url, api_key))
        _print_balance("第 1 步：调用前精确余额（来自官方 /user/balance 接口）", before)
    except Exception as e:
        print(f"查询余额失败：{type(e).__name__}: {e}（未打印 key）")
        lines.append(f"- 调用前余额查询失败：{type(e).__name__}")
        before = []

    # 固定相同前缀（利于第二次请求命中 DeepSeek 自动上下文缓存）
    sys_prompt = (
        "你是跨境电商售后政策助手。我们店铺 US 站无理由退货窗口为商品签收后 30 天（含第 30 天当天），"
        "EU 站为签收后 14 天，UK 站为签收后 28 天。退款需提交工单经主管审批，实际到账以支付渠道处理为准。"
        "请始终用一句话简洁回答，不超过 35 字。"
    )
    user_q = "US 站的退货窗口是多少天？第 30 天还能申请退货吗？"

    agg = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "cache_read_tokens": 0, "cache_miss_tokens": 0}
    lines.extend(["## 逐次 API 返回的真实 Token 用量（同步返回，无延迟）", ""])

    for idx in (1, 2):
        print(f"\n正在发送第 {idx}/2 次极短测试请求（max_tokens=50）...", flush=True)
        msg = llm.invoke([SystemMessage(content=sys_prompt), HumanMessage(content=user_q)])
        u = _extract_usage_from_msg(msg)
        for k in agg:
            agg[k] += u[k]
        cost_one = estimate_cost_cny(model, u)
        cost_str = cost_one.get("total_cost_cny", "未知")
        line_s = (
            f"第 {idx} 次：输入 {u['input_tokens']} tok（缓存命中 {u['cache_read_tokens']} / 未命中 {u['cache_miss_tokens']}），"
            f"输出 {u['output_tokens']} tok，合计 {u['total_tokens']} tok；按当前单价估算本次约 ¥{cost_str} 元。"
        )
        print("  " + line_s, flush=True)
        print(f"  模型回答预览：{str(msg.content)[:80]}", flush=True)
        lines.extend([
            f"### 第 {idx} 次调用",
            f"- 用量：`{u}`",
            f"- 本次估算费用：**¥{cost_str} 元**（{cost_one.get('period', '')}单价）",
            f"- 模型返回文本：`{str(msg.content).strip()}`",
            "",
        ])
        if idx == 1:
            time.sleep(1.5)  # 给上下文缓存落盘一点时间

    total_cost = estimate_cost_cny(model, agg)
    print("\n=== 两次请求合计用量与估算费用 ===")
    print(f"输入 {agg['input_tokens']} tok（缓存命中 {agg['cache_read_tokens']} / 未命中 {agg['cache_miss_tokens']}），输出 {agg['output_tokens']} tok")
    est_str = total_cost.get("total_cost_cny", "未知")
    fen_str = str((Decimal(est_str) * Decimal(100)).quantize(Decimal("0.0001"))) if est_str != "未知" else "未知"
    print(f"按官方单价估算合计费用：¥{est_str} 元（{total_cost.get('period', '')}，约合 {fen_str} 分钱）")

    lines.extend([
        "## 汇总与官方单价估算",
        "",
        f"- 合计用量：`{agg}`",
        f"- 估算总费用：**¥{est_str} 元人民币**（计价时段：`{total_cost.get('period', '')}`，单价基准：缓存命中 ¥{total_cost.get('hit_price_per_1m')} / 未命中 ¥{total_cost.get('miss_price_per_1m')} / 输出 ¥{total_cost.get('out_price_per_1m')} 每百万 tokens）",
        "",
        "## 官方余额接口前后差额（Decimal 精确差值）",
        "",
    ])

    # 调用后立即查一次，若余额没变再轮询最多约 20 秒观察入账延迟
    after = []
    delta_text = "未获取"
    for attempt in range(5):
        if attempt > 0:
            time.sleep(5)
        try:
            after = summarize_balance(fetch_deepseek_balance(base_url, api_key))
        except Exception as e:
            print(f"第 {attempt+1} 次查询调用后余额失败：{type(e).__name__}")
            continue
        changed = False
        diffs = []
        if before and after and len(before) == len(after):
            for b, a in zip(before, after):
                d_total = b["total"] - a["total"]
                d_granted = b["granted"] - a["granted"]
                d_top = b["topped_up"] - a["topped_up"]
                diffs.append(f"- {a['currency']}：总余额减少 **¥{d_total}**，赠送金减少 **¥{d_granted}**，充值金减少 **¥{d_top}**")
                if d_total != 0 or d_granted != 0 or d_top != 0:
                    changed = True
            delta_text = "\n".join(diffs)
        else:
            delta_text = "两次查询的币种条目不一致，无法直接做差。"
        if changed or attempt == 4:
            break

    _print_balance("调用后最近一次精确余额", after)
    print("\n=== 前后精确差额 ===")
    print(delta_text)
    for ln in delta_text.splitlines():
        lines.append(ln)

    lines.extend([
        "",
        "## 为什么在开放平台网页上容易「看不到用量/余额减少」",
        "",
        "1. 金额太小，网页只显示到小数点后 2 位（分）：本次两次极短请求总费用约零点零零几元，四舍五入后余额数字看起来完全没变。",
        "2. 优先扣赠金：官方规则是充值金与赠金同时存在时优先扣赠送余额（granted_balance）。如果你盯着「充值余额」那一栏看，它不会动；要看「赠送余额」或总余额精确值。",
        "3. 账务有分钟级入账延迟：/user/balance 接口和网页账单明细都可能有入账延迟（如果上面第 4 步立即查的差额是 0，稍等 1~5 分钟在开放平台「费用明细 / 用量统计」里按 API Key 筛选即可看到记录）。",
        "4. DeepSeek 聊天 App（chat.deepseek.com）与开放平台 API 是两套独立系统：在 App 里聊天免费，不会因为 API 调用而扣次数或余额；反过来 API 扣费也不会让 App 的免费次数减少。",
        "",
        "> 注：上方 Token 用量来自模型接口每次响应同步返回的 usage 字段，是绝对精确的计量值；余额入账如存在延迟，以稍后官方账单页为准。",
    ])

    out = PROJECT_ROOT / "reports" / "deepseek_usage_audit.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\n对账报告已保存：{out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
