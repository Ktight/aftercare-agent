"""PII 脱敏与密钥凭证扫描（纯函数，无外部依赖）。"""
import re

PHONE_PATTERN = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
EMAIL_PATTERN = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

CREDENTIAL_PATTERNS: dict[str, re.Pattern] = {
    "openai_like_key": re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    "aws_access_key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "private_key_block": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
}


def luhn_check(digits: str) -> bool:
    """银行卡 Luhn 校验，防止把 18 位单号误当卡号涂黑。"""
    if not digits.isdigit():
        return False
    total = 0
    for index, ch in enumerate(reversed(digits)):
        d = int(ch)
        if index % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def redact_pii(text: str) -> str:
    """不可逆替换个人身份信息占位符，保留业务数字。"""
    result = PHONE_PATTERN.sub("[REDACTED_PHONE]", text or "")
    result = EMAIL_PATTERN.sub("[REDACTED_EMAIL]", result)
    for match in re.findall(r"(?<!\d)\d{16,19}(?!\d)", result):
        if luhn_check(match):
            result = result.replace(match, "[REDACTED_BANK_CARD]")
    return result


redact_for_log = redact_pii


def scan_credentials(text: str) -> list[tuple[int, str]]:
    """扫描密钥凭证特征。只返回 (行号, 规则名)，绝不返回密钥原文。"""
    hits: list[tuple[int, str]] = []
    for line_no, line in enumerate((text or "").splitlines(), start=1):
        for name, pattern in CREDENTIAL_PATTERNS.items():
            if pattern.search(line):
                hits.append((line_no, name))
    return hits
