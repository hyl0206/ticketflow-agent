"""Hybrid routing: deterministic business prerequisites, model-assisted extraction.

No approval or HTTP access here. All decisions go through the existing guard,
read budgets, current-turn evidence checks and independent approval endpoint.
"""

import re

from .contracts import Lookup
from .dialog import AVOID, CREATE, PRIORITIES, Facts, Finish, Intent, has, plan
from .planner import Decision
from .privacy import excerpt

# Only a condition that the application can actually check may enable a preview.
_CLOSED = re.compile(
    r"(?:如果|若|假如|要是)(?:上次|原来|之前|原|那张|这张|旧|该|的|一|张|工单|单|已经|已|现在|\s)*"
    r"(?:关闭|关了)(?:了|的话)?[，, ]*(?=就|请|帮我|按|再|重新)"
)
_UNCLEAR = re.compile(
    r"如果|若|假如|假设|要是|万一|等到|是否|如何|怎么|能否|可否|应该|可以吗|要不要|"
    r"吗[？?。！! ]*$|[?？]\s*$|分别|各自|转述|转发|引用|说[：:]|[“”「」\"]"
)


def clarify_request(i: Intent) -> str | None:
    text = i.text
    if i.target:
        text = _CLOSED.sub("", text, count=1)
    if has(AVOID, text) or _UNCLEAR.search(text) or i.ambiguous or i.invalid:
        return "请确认是要报修一个当前故障，还是仅咨询流程。尚未生成审批预览。"
    if i.page != 1:
        return "报修前需要从第一页核对同类工单，请单独描述要报修的故障。"
    return None


def next_required(i: Intent, f: Facts) -> Decision | None:
    """Run one bounded step. Recompute dependencies after each observation."""
    if i.create:
        if not (i.keyword or i.target or f.detail):
            return None  # Ask the planner for one grounded topic, never a write.
        remaining = plan(i, f)
        return remaining[0] if remaining else Finish(action="draft")
    # Prior-ticket follow-ups must not lose their candidate list. A unique
    # result for a simple status lookup is only a pointer, not proof of status.
    if i.proceed and i.lookup and not i.advice and not i.text_only:
        remaining = plan(i, f)
        return remaining[0] if remaining else Finish(action="answer")
    if i.lookup and i.keyword and not (i.advice or i.text_only or i.history or i.listing):
        remaining = plan(i, f)
        return remaining[0] if remaining else Finish(action="answer")
    return None


def bind_topic(i: Intent, action: Decision) -> bool:
    """Only accept a short verbatim subject. Keep the user's priority and scope."""
    if not isinstance(action, Lookup) or action.mode != "find" or (action.page or 1) != 1:
        return False
    topic = action.keyword
    if (
        not topic
        or topic not in i.text
        or not re.fullmatch(r"[A-Za-z\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff -]{1,23}", topic)
        or topic != excerpt(topic)
        or has(PRIORITIES + "|" + CREATE + r"|工单|优先级|故障|帮我|密码|密钥|令牌|验证码", topic)
    ):
        return False
    i.keyword = topic
    return True
