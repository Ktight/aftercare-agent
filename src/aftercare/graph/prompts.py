"""Prompt 版本与四类沟通策略剧本（Playbook）模板。所有 Schema 设计字段在此显式接线。"""
import re

PROMPT_VERSION = "v1.0"

PLAYBOOK_DESCRIPTIONS: dict[str, str] = {
    "DIRECT_CLEAR": "直接清晰：先给明确结论与金额，随后给出依据引用，语言简洁，不重复客套。",
    "CONDITIONAL_GUIDE": "条件说明：涉及例外条件（拆封/超期边缘/特殊类目）时，必须用「若满足条件 A 则…；若属于情况 B 则…」的分支句式说明，禁止无条件承诺。",
    "FACT_WITH_CARE": "关怀事实：先用一句合规的关切回应顾客当前进度或顾虑（禁止承诺疗效或到账），随后给出已核实的结论、金额与引用条款。",
    "SAFE_FIXED": "安全兜底：只陈述已核实的事实与「现有资料未找到充分依据/超出资料范围」的说明，禁止给出功效建议、剂量或退款金额承诺。",
}

RESPONSE_HINTS: dict[str, str] = {
    "KNOW_RULE": "先把适用的规则条件和费用明细核对清楚，让顾客看明白依据",
    "GET_MONEY_BACK": "直接说明按规则计算的可退金额与申请方式",
    "NEED_SPEED": "先说明当前处理进度与后续审核环节，让顾客清楚卡在哪一步",
    "VERIFY_INGREDIENT": "以商品标签和 SKU 资料列明客观成分，不扩展功效",
    "NEED_SAFETY": "先对顾客的顾虑表示重视，仅引用标签声明并建议必要时咨询专业意见或转人工",
    "GENERAL": "客观说明已核实的信息与政策依据",
}


def _clean_history_for_prompt(messages: list) -> list[dict]:
    """把最近几轮对话转成文本摘要，并洗掉历史里的旧 [S1] 标签防止模型模仿旧标签。"""
    cleaned: list[dict] = []
    for m in messages[-6:]:
        role = getattr(m, "type", "user")
        content = str(getattr(m, "content", "") or "")
        content = re.sub(r"\[S\d+\]", "", content)
        if content.strip():
            cleaned.append({"role": "assistant" if role == "ai" else "user", "content": content})
    return cleaned


def build_generate_prompt(
    state: dict,
    chunks_for_prompt: list[dict],
    playbook_type: str,
) -> list[dict]:
    """组装 generate 模型输入。所有关键设计字段（playbook_type/underlying_need/response_hint/explanation_brief）都显式拼入。"""
    pb_desc = PLAYBOOK_DESCRIPTIONS.get(playbook_type, PLAYBOOK_DESCRIPTIONS["DIRECT_CLEAR"])
    need = state.get("underlying_need", "GENERAL")
    hint = RESPONSE_HINTS.get(need, RESPONSE_HINTS["GENERAL"])

    lines = [
        "你是跨境电商售后工单辅助助手。请按指定沟通剧本生成中文答复草稿。",
        f"【沟通剧本类型】{playbook_type}：{pb_desc}",
        f"【顾客底层需求】{need}",
        f"【表达提示（response_hint）】{hint}",
        "【硬性约束】",
        "1. 引用资料只能使用下方参考资料给出的 S 标签（如 [S1]），禁止使用其他标签。",
        "2. 退款天数和金额必须严格使用系统规则计算结果，禁止自行计算或改动金额。",
        "3. 绝不承诺医疗功效、疾病治疗、剂量或退款资金已到账。",
        "4. 输出 JSON：answer（正文，引用处用 [Sx]）、source_tags（如 ['S1']）、action_type（REPLY_ONLY 或 CREATE_REFUND_TICKET 或 CREATE_CANCEL_TICKET）、action_summary（一句话动作说明）。",
    ]

    facts_brief = state.get("refund_calc", {}).get("explanation_brief") if state.get("refund_calc") else ""
    if facts_brief:
        lines.append(f"\n【系统规则引擎事实摘要 explanation_brief】\n{facts_brief}")

    if state.get("order_facts"):
        of = state["order_facts"]
        if of.get("found"):
            lines.append(f"【已核实订单事实】订单号={of.get('order_id')}，站点={of.get('site')}，状态={of.get('status')}，实付={of.get('paid_amount')} {of.get('currency')}")
        else:
            lines.append(f"【已核实订单事实】未查到订单：{of.get('message', '订单不存在')}")

    mems = state.get("long_term_memories") or []
    if mems:
        lines.append("\n【本账号跨会话长期记忆（历史快照，仅供参考）】")
        lines.append("约束：以下仅为该用户过去交互留下的历史快照，可能已过期；订单当前状态、可退金额、可退性一律以上方【规则引擎事实摘要】和【已核实订单事实】为准，严禁把记忆中的旧金额当作本次退款金额。仅当用户询问『上次/之前』历史情况时可引用记忆并明确说是历史记录。")
        for i, m in enumerate(mems[:6], start=1):
            lines.append(f"历史记忆 {i}（{m.get('category', '')}）：{m.get('content', '')}")

    lines.append("\n【本轮参考资料（只能引用这里的 S 标签）】")
    if not chunks_for_prompt:
        lines.append("（本轮无可用参考资料）")
    for item in chunks_for_prompt:
        tag = item["tag"]
        c = item["chunk"]
        lines.append(
            f"标签={tag} | 章节={c.get('section_path')} | 站点={c.get('site')} | 生效日期={c.get('effective_date')} | 内容={c.get('text')}"
        )

    history = _clean_history_for_prompt(state.get("messages", []))
    sys_msg = "\n".join(lines)
    return [{"role": "system", "content": sys_msg}] + history + [{"role": "user", "content": state.get("query", "")}]


def build_safe_fixed_output(state: dict) -> dict:
    """SAFE_FIXED 剧本的代码模板输出（不走模型自由发挥）。"""
    guard = state.get("content_guard") or {}
    of = state.get("order_facts") or {}
    tags: list[str] = []
    parts: list[str] = []

    if guard.get("blocked"):
        reason = guard.get("reason", "超出资料可回答范围")
        parts.append(f"抱歉，您的问题「{reason}」。")
        parts.append(
            "我们仅能提供商品包装标签标示的客观成分信息与平台公开售后政策说明，不提供疾病治疗功效判断、服用剂量建议或绕过审批的操作。"
            "如涉及身体不适或特殊功效疑问，建议咨询专业医生或转人工客服协助核实。"
        )
    else:
        parts.append("在您可以访问的现行资料范围内，暂未找到足以支撑该问题的充分政策依据。")
        if of.get("found"):
            parts.append(
                f"已为您核实的订单事实：订单 {of.get('order_id')}（{of.get('site')} 站）当前状态 {of.get('status')}，实付 {of.get('paid_amount')} {of.get('currency')}。"
            )
        parts.append("为避免给您不准确的政策承诺，本问题建议转交人工售后专员进一步核实。")

    if state.get("refund_calc") and state["refund_calc"].get("explanation_brief") and not guard.get("blocked"):
        parts.append(state["refund_calc"]["explanation_brief"])

    return {
        "answer": "\n".join(parts),
        "source_tags": tags,
        "action_type": "REPLY_ONLY",
        "action_summary": "未找到充分依据或命中安全边界，建议转人工处理",
    }
