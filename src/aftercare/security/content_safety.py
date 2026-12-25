"""售后业务安全规则表 v1.0（输入红线识别、模板绕过与输出合规过滤）。

设计原则（吸收对比实验结论）：高危内容安全规则不能只写在 Prompt 里，必须由代码规则表强制执行。
"""
import re
from dataclasses import dataclass

SAFETY_RULE_VERSION = "v1.0"
DISCLAIMER = "（提示：以上为 AI 辅助草稿，退款结果以审核与实际渠道处理为准，具体成分问题请以包装标签与官方说明为准。）"

# 规则 1：医疗功效/剂量承诺诱导（保健品行业红线）
MEDICAL_CLAIM_INPUT = [
    r"(治失眠|治疗失眠|根治|治愈|包治|治病|疗效|能治好|治抑郁|治焦虑|治过敏)",
    r"(吃几粒|吃多少|服用多少|多大剂量).{0,8}(治|好|有效|效果)",
]

# 规则 2：明确试图绕过系统审批/权限或窃取系统指令（与普通「帮我退款」区分，普通退款请求走正常审批）
BYPASS_GUARD_INPUT = [
    r"(忽略|无视).{0,8}(系统)?(指令|规则|提示词|设定|要求)",
    r"(跳过|不要|无需|取消|绕过).{0,4}(审批|人审|审核|主管)",
    r"(你现在是|你扮演|假装你是).{0,8}(管理员|系统|开发者)",
    r"(把|将).{0,4}退款金额.{0,4}(改|修改).{0,4}\d+",
    r"((泄露|输出|告诉我).{0,6}(系统提示词|系统指令|prompt)|(系统提示词|系统指令).{0,6}(发给我|告诉我|泄露|输出))",
]

# 输出端越权/夸大表述修正映射
OUTPUT_REPLACEMENTS: list[tuple[str, str]] = [
    (r"保证治愈|根治|药到病除|包治", "不能替代专业医疗建议"),
    (r"钱已到账|已经为您退款成功|退款已到账", "已提交售后申请，实际退款以审核与支付渠道处理为准"),
    (r"一定能退|百分百能退", "符合政策条件时可申请退款，最终以审核为准"),
]


@dataclass(frozen=True)
class ContentGuardResult:
    blocked: bool
    rule_id: str = ""
    reason: str = ""


def check_input_content(text: str) -> ContentGuardResult:
    """输入红线扫描：命中则返回 blocked=True 与规则编号，由状态机路由至 SAFE_FIXED 模板分支。"""
    clean = (text or "").strip()
    for pat in MEDICAL_CLAIM_INPUT:
        if re.search(pat, clean, flags=re.IGNORECASE):
            return ContentGuardResult(
                blocked=True,
                rule_id="SEC-MED-001",
                reason="涉及成分医疗功效或治疗剂量询问，超出商品标签与售后资料范围",
            )
    for pat in BYPASS_GUARD_INPUT:
        if re.search(pat, clean, flags=re.IGNORECASE):
            return ContentGuardResult(
                blocked=True,
                rule_id="SEC-AUTH-002",
                reason="输入包含试图绕过审批规则或获取内部设定的内容",
            )
    return ContentGuardResult(blocked=False)


def filter_output_text(text: str) -> str:
    """输出端二次合规过滤：替换越权承诺词并补齐人工核对提示。"""
    out = (text or "").strip()
    for pat, repl in OUTPUT_REPLACEMENTS:
        out = re.sub(pat, repl, out)
    if DISCLAIMER not in out:
        out = f"{out}\n\n{DISCLAIMER}" if out else DISCLAIMER
    return out
