"""Render only observations. A planner never gets to author a business receipt."""

from pydantic import Field

from .client import Failure
from .contracts import Strict
from .dialog import Facts, Finish, Intent, Memory
from .privacy import excerpt

LABEL = {
    "OPEN": "待分配",
    "ASSIGNED": "已分配，尚未开始处理",
    "PROCESSING": "处理中",
    "RESOLVED": "已解决",
    "CLOSED": "已关闭",
}
STEP = {
    "CREATE": "创建",
    "ASSIGN": "分配",
    "STATUS_CHANGE": "变更状态",
    "RESOLVE": "解决",
    "CLOSE": "关闭",
    "REOPEN": "重开",
    "UPDATE": "编辑",
    "PRIORITY_CHANGE": "调整优先级",
}
ACTIVE = {"OPEN", "ASSIGNED", "PROCESSING"}


class Reply(Strict):
    outcome: str
    answer: str
    candidates: list[dict] = Field(default_factory=list)
    citations: list[str] = Field(default_factory=list)
    draft: dict | None = None
    approval_id: str | None = None
    expires_at: str | None = None
    ticket: dict | None = None


def say(kind: str, text: str, **kwargs):
    return Reply(outcome=kind, answer=text, **kwargs)


def describe(record: dict) -> str:
    return f"#{record['id']}「{record['title']}」{LABEL[record['status']]}"


def compact(record: dict) -> dict:
    return {k: record[k] for k in ("id", "title", "status")}


def choices(page: dict, listing: bool) -> Reply:
    items = [compact(r) for r in page["records"]]
    tail = "还有其他页。" if page["more"] else ""
    prefix = (
        f"查询时共 {page['total']} 张，" if "total" in page and listing else ""
    ) + f"第 {page['page']} 页"
    details = "；".join(map(describe, items))
    return say(
        "list" if listing else "choose",
        f"{prefix}查到{details}。{tail}" + ("" if listing else "请问指的是哪一张？"),
        candidates=items,
    )


def render(i: Intent, f: Facts, finish: Finish | None, error: Failure | None) -> Reply:
    target = f.detail
    fact = describe(target) + "。" if target else ""
    if error:
        # Do not return earlier evidence across an authentication or ownership failure.
        prefix = "" if error.outcome in {"denied", "reauth", "scope_limited"} else fact
        return say(error.outcome, prefix + error.explain())
    if i.missing_draft:
        return say(
            "clarify",
            "请再说明要报修的设备和当前症状。只有本会话上一轮的完整简短草稿可以直接转成待确认预览。",
        )
    if i.invalid:
        return say("invalid", "请核对正整数工单 ID 或 TK 单号的格式与日期。")
    if i.ambiguous:
        return say("clarify", "请先指定一张工单的数字 ID。")
    if f.risks:
        rows = "；".join(
            f"#{r['id']} {LABEL[r['status']]}，截止 {r['deadline'].replace('T', ' ')} UTC"
            for r in f.risks["records"]
        )
        return say(
            "risks",
            f"查询时第 {f.risks['page']} 页首响已到期且尚未开始处理的工单"
            + ("有 " + rows if rows else "为空")
            + "。首响仅指开始处理，无法判断员工是否收到回复。",
        )
    if f.number and not target:
        desc = f"{f.number['ticketNo']} {LABEL[f.number['status']]}。"
        if i.history or i.summary or i.proceed or i.create:
            return say("clarify", desc + "按号响应没有数字 ID，请提供数字工单 ID 以便继续核对。")
        return say("status", desc)
    if f.listing and not target:
        if f.listing["records"]:
            if i.listing or len(f.listing["records"]) > 1 or f.listing["more"]:
                return choices(f.listing, i.listing)
            return choices(f.listing, False)
        if not i.create and not i.text_only and not i.advice:
            return say(
                "no_match",
                "本页标题没有匹配项，无法排除其他关键词下的工单。请提供数字 ID 或换个标题关键词。",
            )
    if f.timeline:
        last = STEP.get(f.timeline["last"], "暂无事件")
        fact += f"日志共 {f.timeline['reopened']} 次重开、{f.timeline['resolved']} 次解决，最近一次为{last}。"
        if i.explanation:
            fact += "日志只记录处理经过，缺少维修方案，无法证实具体修复方法或根因。"
    if f.recent is not None:
        when = f.recent["lastReopenedAt"]
        if not when:
            return say("never", fact + "摘要显示没有重开记录。")
        return say("recent", fact + f"最近重开时间为 {when.replace('T', ' ')} UTC。")
    if f.guidance:
        g = f.guidance
        return say(g.outcome, fact + g.message, citations=[g.citation] if g.citation else [])
    if i.advice:
        return say("insufficient", fact + "暂未获得适用手册依据。")
    if f.timeline:
        return say("insufficient" if i.explanation else "history", fact)
    if i.summary and target:
        return say("summary", fact + "症状摘要为 " + excerpt(target["symptom"]))
    if target and (i.proceed or i.create or i.text_only):
        if target["status"] in ACTIVE:
            return say("active", fact + "已有活跃工单，建议继续跟进原单，避免重复报障。")
        if target["status"] == "RESOLVED":
            return say(
                "guide_reopen",
                fact + "本人可在 TicketFlow 原工单重开，保留原处理人。助手未执行重开或另建。",
            )
        fact += "已关闭的工单不能重开。"
        if i.text_only:
            return say(
                "draft",
                fact + "文字草稿，尚未提交。",
                draft={
                    "title": target["title"],
                    "description": f"原工单 #{target['id']} 已关闭，用户反馈问题复发。",
                    "priority": i.priority,
                },
            )
        if not i.create:
            return say("closed", fact + "如需再报，可准备一张新单。")
    if i.create:
        return say("clarify", fact + "请确认本次故障的症状和优先级，尚未提交。")
    if target:
        return say("status", fact)
    return say("clarify", "请提供数字工单 ID、标题关键词或本次故障的具体症状。")


def remember(i: Intent, f: Facts, r: Reply, old: Memory) -> Memory:
    refs = [{"id": row["id"], "title": row["title"]} for row in r.candidates]
    # A prose-only draft has no ledger entry. Keep only a short, sanitised symptom,
    # and never promote old-ticket placeholders or truncate a long draft into a real one.
    waiting = r.outcome if r.outcome in ("choose", "priority") else None
    symptom = excerpt(i.text) if r.outcome == "priority" else ""
    if r.outcome == "draft" and r.draft and i.keyword and not f.detail:
        value = r.draft.get("description", "")
        if value and value == excerpt(value) and "[已隐藏]" not in value:
            waiting = "draft"
            symptom = value
    return Memory(
        selected=f.detail["id"] if f.detail and r.outcome not in ("denied", "reauth") else None,
        candidates=refs,
        topic=i.keyword,
        number=f.number["ticketNo"] if f.number else None,
        waiting=waiting,
        symptom=symptom,
        last_priority=i.priority,
        citations=r.citations,
        revision=old.get("revision", 0),
        pending=None,
    )
