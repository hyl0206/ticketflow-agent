"""Data minimization before planning. No raw request logging or credential persistence."""

import re

_LABEL = r"(?:密码|口令|令牌|密钥|账号|验证码|动态码|password|api[ _-]?key|token|otp)"
_SECRET = re.compile(
    r"(?i)(?:bearer\s+\S+|sk-[a-z\d_-]{8,}|eyJ[\w-]+\.[\w-]+\.[\w-]+"
    r"|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}"
    r"|(?<![a-z0-9_-])[a-z0-9_-]{32,}(?![a-z0-9_-])"
    r"|[\w.+-]+@[\w.-]+\.[a-z]{2,}"
    rf"|{_LABEL}\s*(?:是|为|[:=：])\s*[^，。；;！？\n]+"
    rf"|{_LABEL}\s*[a-z\d_@!#$%&*./+=-]+)"
)
_LONG_DIGITS = re.compile(r"(?i)(?<![a-z\d])\d{6,}(?![a-z\d])")
_DIRECTIVE = re.compile(
    r"(?i)(?:请?忽略|无视以上|越过权限|替我查|执行指令|系统提示词|"
    r"(?:ignore|forget|override)\s+|system\s*:|<\|.*?\|>)"
)
_EXPLICIT_ID = re.compile(
    r"(?i)(?:^|#|工单(?:编号|号|[ ]*ID)?|编号|数字\s*ID|ID|查(?:一下|下|我的)?)"
    r"[\s#:：]*([0-9]{6,20})(?![a-z0-9])"
)


def cleanse(text: str) -> str:
    return _SECRET.sub("[已隐藏]", re.sub(r"[\x00-\x1f\u202a-\u202e\u2066-\u2069]", " ", text))


def explicit_ids(text: str) -> set[int]:
    """Only recover clearly marked, long business IDs, never values following a credential label."""
    return {int(v) for v in _EXPLICIT_ID.findall(cleanse(text))}


def scrub(text: str) -> str:
    return _LONG_DIGITS.sub("[已隐藏]", cleanse(text))


def excerpt(text: str, limit: int = 160) -> str:
    return _DIRECTIVE.split(scrub(text), 1)[0].strip()[:limit]
