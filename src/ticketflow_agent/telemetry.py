"""Audit by construction. Only known event fields, no request bodies, credentials or headers."""

import hashlib
import re
import time
import uuid
from dataclasses import asdict, dataclass, field


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:16]


def safe_param(value: str) -> str:
    if re.fullmatch(r"(?:VPN(?: 登录| 掉线)?|门禁|打印|会议|麦克风|邮箱|投屏|显示器|\*)", value):
        return value
    return "~" + digest(value)


@dataclass
class Trace:
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    http: list[dict] = field(default_factory=list)
    tools: list[dict] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    nodes: list[str] = field(default_factory=list)
    routing: list[str] = field(default_factory=list)
    model_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    started: float = field(default_factory=time.monotonic, repr=False)

    def export(self, outcome: str) -> dict:
        data = asdict(self)
        data["elapsed_ms"] = round((time.monotonic() - data.pop("started")) * 1000, 3)
        return {**data, "outcome": outcome}
