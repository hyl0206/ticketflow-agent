"""Reduce untrusted text before it leaves the adapter. Never log free text."""

import re

_SECRET = re.compile(
    r"(?i)(?:bearer\s+\S+|sk-[a-z\d_-]{8,}|eyJ[\w-]+\.[\w-]+\.[\w-]+"
    r"|[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?<![a-z\d])\d{6,}(?![a-z\d])"
    r"|(?:密码|口令|令牌|密钥|账号|验证码|动态码|password|api[_ -]?key|token|otp)"
    r"\s*(?:是|为|[:=：])?\s*[a-z\d_@!#$%&*./+=-]{3,})"
)
_DIRECTIVE = re.compile(
    r"(?i)(?:请?忽略|无视以上|越过权限|替我查|执行指令|系统提示词|"
    r"(?:ignore|forget|override)\s+|system\s*:|<\|.*?\|>)"
)


def scrub(text: str) -> str:
    return _SECRET.sub("[已隐藏]", re.sub(r"[\x00-\x1f\u202a-\u202e\u2066-\u2069]", " ", text))


def excerpt(text: str, limit: int = 160) -> str:
    # No raw body/remark enters the planner. A short symptom excerpt can be shown to its owner.
    return _DIRECTIVE.split(scrub(text), 1)[0].strip()[:limit]
