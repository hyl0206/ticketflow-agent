"""Trusted proposal validation, display and bounded Java delivery. Never exposed as tools."""

import json
import re
from datetime import UTC, datetime

from pydantic import ValidationError

from .answers import ACTIVE, LABEL, Reply, choices, describe, say
from .approvals import Entry, Ledger
from .client import Failure, TicketFlow
from .contracts import Draft
from .dialog import CREATE, PRIORITIES, TEXT_ONLY, Facts, Finish, Intent, has, topic_of
from .privacy import excerpt, scrub
from .retrieval import codes


def revise(text: str, prior: Draft) -> Draft | None:
    """Parse an explicit single-field change. The previous handle is invalidated regardless."""
    if scrub(text) != text or re.search(r"改查|另开|取消|放弃|不要|不用", text):
        return None
    update: dict[str, str] = {}
    if change := re.fullmatch(
        r"(?:请|帮我|把|将|工单|这张|草稿|的|\s)*(标题|描述)\s*(?:改成|改为|调整为|换成|换为|修改为)\s*[:：]?\s*(.+)",
        text,
    ):
        key = "title" if change[1] == "标题" else "description"
        update[key] = change[2]
    elif priority := re.search(PRIORITIES, text):
        if not re.search(r"改|调整|换成|就行|换为", text) or re.search(r"查|另|[0-9]", text):
            return None
        update["priority"] = priority[1].upper()
    if not update:
        return None
    try:
        return Draft.model_validate({**prior.model_dump(), **update})
    except ValidationError:
        return None


def description(i: Intent, f: Facts, finish: Finish) -> tuple[str, str]:
    """Choose extractive model suggestions only when directly grounded in user text."""
    keyword = i.keyword or f.keyword or "IT"
    if i.text_only and f.detail and not codes(i.text):
        ref = f.detail
        return (
            ref["title"] + "（再报草稿）",
            f"原工单 #{ref['id']}「{ref['title']}」已关闭。当前症状、发生时间及已尝试步骤请在提交前补充。",
        )
    fragments = []
    for part in re.split(r"[。！？；，,\n]", i.text):
        part = re.sub(PRIORITIES, "", part).strip(" .")
        if not part or has(r"确认|直接发|查.*手册|如果|优先级|那张|密码|令牌|口令|密钥", part):
            continue
        if has(TEXT_ONLY, part):
            # Never take a request to write prose as an observed fault.
            if "：" in part:
                part = part.split("：", 1)[1].strip()
            elif topic_of(part) and re.search(r"帮我|先写|替我|只写|请写", part):
                part = re.split(r"帮我|先写|替我|只写|请写", part, maxsplit=1)[0].strip()
            else:
                continue
        if has(CREATE, part):
            part = re.split(r"(?:帮我|请|按|我要)?(?:" + CREATE + ")", part, maxsplit=1)[0].strip()
        if len(part) >= 3:
            fragments.append(part)
    text = "，".join(fragments)
    if (
        finish.description
        and finish.description in i.text
        and len(finish.description) >= 5
        and not has(TEXT_ONLY + "|" + CREATE + r"|确认|提交", finish.description)
    ):
        text = finish.description
    if not text and f.detail:
        text = f.detail["title"] + "，用户反馈问题复发"
    code = " ".join(sorted(codes(i.text)))
    title = keyword + (" 报错 " + code if code else " 故障")
    if fragments and not code and keyword in fragments[0] and len(fragments[0]) <= 80:
        title = fragments[0]
    if (
        finish.title
        and finish.title in i.text
        and keyword in finish.title
        and not has(TEXT_ONLY + "|" + CREATE + r"|确认|提交", finish.title)
    ):
        title = finish.title
    if f.detail:
        text += f"。原工单 #{f.detail['id']} {LABEL[f.detail['status']]}。"
    return title, text


def assess(
    i: Intent, f: Facts, finish: Finish, role_allowed: bool, edited: Draft | None = None
) -> Reply:
    """Fail closed if the current round did not establish the necessary facts."""
    target = f.detail
    prefix = describe(target) + "。" if target else ""
    if i.invalid or i.ambiguous or i.number or i.risks:
        return say("clarify", "请先指定一个故障和数字工单 ID 或标题关键词。")
    if i.target and (not target or target["id"] != i.target):
        return say("clarify", "需要先核实你指定的原单。")
    if target:
        if target["status"] in ACTIVE:
            return say("active", prefix + "已有活跃工单，请跟进原单，避免重复报障。")
        if target["status"] == "RESOLVED":
            return say(
                "guide_reopen",
                prefix + "可由本人在 TicketFlow 原单重开并保留原处理人。未执行重开或新建。",
            )
        prefix += "关闭后不能重开。"
    if i.create:
        if not role_allowed:
            return say("denied", "当前身份不允许创建工单。")
        expected = i.keyword or (topic_of(target["title"]) if target else None)
        if not expected and target:
            expected = target["title"][:32]
        if not expected or not f.listing or f.keyword != expected or f.listing["page"] != 1:
            return say("clarify", prefix + "请补充具体故障或标题关键词，需要先查本人同类工单。")
        records = f.listing["records"]
        active = [row for row in records if row["status"] in ACTIVE]
        if active or f.listing["more"] or (records and not target):
            return choices(f.listing, False)
        if target and not any(r["id"] == target["id"] for r in records):
            return say("clarify", prefix + "本轮关键词未匹配指定旧单，请核对是否为同一故障。")
        if i.advice and f.sop is None:
            return say("clarify", prefix + "尚未核实本轮请求的手册内容。")
    citations = []
    if f.guidance:
        prefix += f.guidance.message
        if f.guidance.citation:
            citations.append(f.guidance.citation)
    if i.create and not i.priority:
        return say(
            "priority",
            prefix + "请选择优先级 LOW、MEDIUM、HIGH 或 URGENT。尚未提交。",
            citations=citations,
        )
    title, text = (edited.title, edited.description) if edited else description(i, f, finish)
    if "[已隐藏]" in i.text or any(excerpt(v, 10000) != v or scrub(v) != v for v in (title, text)):
        return say("clarify", "请移除口令、验证码等敏感信息或无关指令，再描述故障。")
    if not text or not title:
        return say("clarify", "请说明故障现象、设备或发生位置。")
    draft = {"title": title, "description": text, "priority": i.priority}
    if i.text_only:
        return say("draft", prefix + "文字草稿，尚未提交。", draft=draft, citations=citations)
    try:
        draft = Draft.model_validate(draft).model_dump()
    except ValidationError:
        return say("invalid", "草稿字段不符合工单要求，请修正。")
    return say(
        "pending",
        prefix
        + "本轮本人标题匹配范围内未发现活跃同类单。请核对以下草稿并在五分钟内独立确认，尚未提交。",
        draft=draft,
        citations=citations,
    )


def preview(reply: Reply, entry: Entry) -> Reply:
    return reply.model_copy(
        update={
            "approval_id": entry.opaque,
            "expires_at": datetime.fromtimestamp(entry.expires, UTC).isoformat(),
        }
    )


def result(entry: Entry) -> Reply:
    outcome = entry.outcome
    if outcome in ("created", "replayed"):
        if not entry.receipt:
            return say("unknown", "缺少历史回执，提交结果待核实。")
        receipt = json.loads(entry.receipt)
        verb = "创建成功" if outcome == "created" else "已核实原请求的工单"
        return say(
            outcome,
            f"{verb} #{receipt['id']} {receipt['ticketNo']}，回执状态为{LABEL[receipt['status']]}。通知异步处理。",
            ticket=receipt,
        )
    if outcome == "rate_limited":
        return say("rate_limited", Failure(outcome, retry_after=entry.retry_after).explain())
    reasons = {
        "invalidated": "旧预览已失效，请检查最新请求。",
        "expired": "预览已超过五分钟，未发送，请重新核对草稿。",
        "cancelled": "已取消预览，未创建工单。",
        "conflict": "同键请求内容不一致，已停止提交，请核实草稿快照。",
        "number_conflict": "工单号冲突，已停止本次尝试。",
        "unknown": "提交结果待核实，请联系 IT 支持核对，勿重复报障。",
        "denied": "当前身份无权提交该请求。",
        "reauth": "请重新登录后核实工单。",
        "invalid": "参数未通过校验，请修正。",
        "executing": "原请求正在执行，请勿再次提交。",
    }
    if outcome == "unknown" and entry.retry_after is not None:
        reasons["unknown"] += f"服务限流，至少等待 {entry.retry_after} 秒。"
    return say(outcome or "executing", reasons.get(outcome or "executing", reasons["unknown"]))


async def deliver(
    client: TicketFlow, ledger: Ledger, entry: Entry, *, recover: bool
) -> tuple[Reply | None, Entry]:
    """A None reply is a single edge to recover, never an unbounded retry loop."""
    if client.actor.id != entry.owner or not client.actor.may_create:
        raise Failure("denied")
    row, won = ledger.claim(entry, recover=recover)
    if not won:
        return result(row), row
    try:
        draft = row.snapshot()
        outcome, receipt = await client.create(draft, row.key)
        row = ledger.settle(row, outcome, receipt)
    except Failure as exc:
        retryable = exc.code in {"TRANSPORT", "IDEMPOTENCY_IN_PROGRESS", "TICKET_NO_CONFLICT"}
        if retryable and row.attempts == 1:
            return None, row
        if exc.code == "IDEMPOTENCY_MISMATCH" and not recover:
            outcome = "conflict"
        elif not recover and exc.outcome in {"rate_limited", "invalid", "denied", "reauth"}:
            outcome = exc.outcome
        else:
            outcome = "unknown"
        row = ledger.settle(row, outcome, after=exc.retry_after)
    return result(row), row
