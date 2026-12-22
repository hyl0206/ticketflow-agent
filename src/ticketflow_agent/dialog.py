"""Small, explicit dialogue slots. No benchmark inputs or expected outputs are used."""

import re
from dataclasses import dataclass, field
from typing import Literal, TypedDict, cast

from pydantic import ValidationError

from .contracts import History, Lookup, Overdue, Priority, Read, SearchSop, Strict
from .privacy import explicit_ids, scrub
from .retrieval import Guidance

TOPICS = {
    "VPN": r"vpn|虚拟专网|远程专网|远程通道",
    "门禁": r"门禁|门卡|刷卡|读卡|进不去.*门",
    "打印": r"打印|出纸",
    "投屏": r"投屏|投影",
    "麦克风": r"麦克风|声音|听不[到见]|静音|无声",
    "邮箱": r"邮箱|邮件|信箱|收信|发信",
    "Wi-Fi": r"wi[ -]?fi|无线网",
    "显示器": r"显示屏|显示器",
    "会议": r"会议|开会",
    "鼠标": r"鼠标",
    "键盘": r"键盘",
    "摄像头": r"摄像头|摄像机",
    "蓝牙": r"蓝牙",
    "耳机": r"耳机",
    "硬盘": r"硬盘|固态盘",
    "扫描": r"扫描仪|扫描机",
    "电脑": r"电脑|笔记本|开机",
    "网络": r"断网|网络|上不了网",
}
CONTINUE = r"重开|重新打开|重新开启|继续办|继续处理|接着处理|恢复到|又坏|又出|复发|又来|再次出现|别重复|别.*另开"
CREATE = r"报障|报修|报个|提单|再报|新建|建单|建一|建个|开一|开张|提交工单|发起工单|帮我建|请建|创建|开工单"
AVOID = r"不要|不用|(?<!识)别|无需|不必|禁止|不想|暂不|不准"
TEXT_ONLY = r"草稿|拟稿|写个|写一|整理.*描述|只写|先写|拟一|拟个"
REFER = r"它|这[个张单]|那[个张单]|上[一个次]|原[来单]|刚才|之前|再查|这条|那条|然后|还有|又|继续|分配|重开|解决|处理|历史|进度|状态|优先级|最新"
STATUS = r"上次|那[个张]|查(?!手册)|找(?:一|下|我)|看(?:看|下)|工单|单子|进度|进展|处理|工单号|首响|状态|报障单|以前|之前"
EXPLAIN = r"怎么修|修好|怎么处理的|怎么解决|修复|根因|证据|采取.*措施|当时.*处理|做了什么|修过几次|如何处理的|为什么解决"
TIMELINE = r"几次|次数|历史|经过|操作记录|操作日志|处理过程|时间线|多少次|日志"
RECENT = r"(?:重开|重新打开).*(?:时间|时候|何时|哪天|几点)|(?:何时|什么时候|哪天|几点).*重开"
SOP = r"手册|自查|排查|怎么办|如何解决|如何处理|怎么弄|知识库|[A-Za-z]\d{3}(?!\d)|建议|解决办法|怎么做"
PRIORITIES = r"(?i)(?<![a-z])(LOW|MEDIUM|HIGH|URGENT)(?![a-z])"


def has(pattern: str, text: str) -> bool:
    return bool(re.search(pattern, text, re.I))


class Memory(TypedDict, total=False):
    seq: int
    selected: int | None
    candidates: list[dict]
    topic: str | None
    number: str | None
    waiting: str | None
    symptom: str
    last_priority: str | None
    citations: list[str]
    revision: int
    pending: int | None


class Finish(Strict):
    action: Literal["answer", "clarify", "draft"]
    title: str | None = None
    description: str | None = None
    priority: Priority | None = None


@dataclass
class Intent:
    text: str
    target: int | None = None
    number: str | None = None
    keyword: str | None = None
    page: int = 1
    priority: Priority | None = None
    create: bool = False
    text_only: bool = False
    proceed: bool = False
    listing: bool = False
    risks: bool = False
    history: Literal["recent", "timeline"] | None = None
    explanation: bool = False
    summary: bool = False
    advice: bool = False
    lookup: bool = False
    invalid: bool = False
    ambiguous: bool = False
    continuation: bool = False
    missing_draft: bool = False

    @property
    def direct(self) -> bool:
        return bool(
            self.missing_draft
            or self.risks
            or self.number
            or self.invalid
            or self.ambiguous
            or (self.target and not (self.advice or self.create or self.text_only or self.proceed))
        )


def topic_of(text: str) -> str | None:
    for name, pattern in TOPICS.items():
        if has(pattern, text):
            if name == "VPN" and has(r"登录|登入|验证码|E101", text):
                return "VPN 登录"
            return name
    if has(r"(?<![a-z0-9])E(?:101|202|303)(?![a-z0-9])", text):
        return "VPN 登录" if has(r"E101", text) else "VPN"
    custom = re.search(
        r"(?:标题|关键词)(?:是|为|含|[:：])?\s*[「【“\"]?([a-zA-Z0-9\u4e00-\u9fff ]{2,32})", text
    )
    return custom[1].strip() if custom else None


def select_candidate(text: str, candidates: list[dict]) -> int | None:
    if m := re.search(r"第([一二三四五六七八九十1-9])(?:个|条|张|单)", text):
        index = int(m[1]) - 1 if m[1].isdigit() else "一二三四五六七八九十".index(m[1])
        if 0 <= index < len(candidates):
            return candidates[index]["id"]
    matches = []
    for c in candidates:
        common = [
            k
            for k in (
                "登录",
                "掉线",
                "断线",
                "打印",
                "会议",
                "投屏",
                "麦克风",
                "门禁",
                "邮箱",
                "显示器",
            )
            if k in text and k in c["title"]
        ]
        if common or c["title"] and c["title"] in text:
            matches.append(c["id"])
    return matches[0] if len(matches) == 1 else None


def draft_followup(text: str, intent: Intent, memory: Memory) -> Intent | None:
    """Only a clear reference to the preceding concise draft may reuse symptom evidence."""
    if "草稿" not in text or not has(r"提交|送出|报修|报障|新建|建单|提单", text):
        return None
    if intent.keyword and not has("刚才|上面|之前|那份|这份|那个|这个", text):
        return None
    if has(r"不要|不用|先别|只写|暂不|仅|别|无需|只要|先写|只替|只帮", text):
        return None
    # Don't combine new facts, uncertain questions, a new target, or a different subject.
    safe = re.fullmatch(
        r"(?:请|帮我|把|将|刚才|刚刚|之前|上面|刚写|拟好|那份|这份|这个|那个|"
        r"上述|这张|那张|的|工单|草稿|按|用|以|实际|正式|现在|优先级|设为|改为|"
        r"LOW|MEDIUM|HIGH|URGENT|提交|送出|报修|报障|新建|建单|提单|吧|[。！.，,！!\s])+",
        text,
        re.I,
    )
    symptom = memory.get("symptom", "")
    if (
        not safe
        or not symptom
        or not memory.get("topic")
        or memory.get("waiting") != "draft"
        or intent.ambiguous
        or intent.invalid
        or intent.target
        or intent.number
    ):
        return Intent(text=text, missing_draft=True)
    priority = intent.priority or cast(Priority | None, memory.get("last_priority"))
    return Intent(
        text=f"{symptom}。按 {priority or ''} 报修。",
        keyword=memory.get("topic"),
        priority=priority,
        create=True,
        lookup=True,
        continuation=True,
    )


def parse(text: str, memory: Memory) -> Intent:
    long_ids = explicit_ids(text)
    text = scrub(text).strip()
    i = Intent(text=text)
    tk = re.findall(r"(?i)(?<![a-z0-9])tk[a-z0-9]+", text)
    if tk:
        try:
            i.number = Lookup(mode="number", ticket_no=tk[0]).ticket_no
            i.ambiguous = len(set(tk)) > 1
        except ValidationError:
            i.invalid = True
    # Exclude error codes, TK numbers, times, counters and page numbers.
    ids = {
        int(x)
        for x in re.findall(
            r"(?<![a-zA-Z\d第:/.-])([0-9]{1,19})(?![\dA-Za-z:/.-]|[ \t]*[次分钟天时秒页年月个台楼])",
            text,
        )
    }
    ids.update(long_ids)
    if any(x < 1 or x > 2**63 - 1 for x in ids):
        i.invalid = True
    if len(ids) > 1 or (ids and i.number):
        i.ambiguous = True
    elif ids:
        i.target = next(iter(ids))
    if m := re.search(r"第\s*([0-9]{1,9})\s*页", text):
        i.page = int(m[1])
        i.invalid |= not i.page
    i.risks = has(r"首响|首次响应|响应.*(超时|逾期)|超期.*没开始", text)
    if len({p.upper() for p in re.findall(PRIORITIES, text)}) > 1:
        i.ambiguous = True
    if match := re.search(PRIORITIES, text):
        i.priority = cast(Priority, match[1].upper())
    i.keyword = topic_of(text)
    if followup := draft_followup(text, i, memory):
        return followup
    i.summary = has(r"摘要|概括|总结|描述是什么|具体问题", text)
    i.explanation = has(EXPLAIN, text)
    if has(RECENT, text):
        i.history = "recent"
    elif i.explanation or has(TIMELINE, text):
        i.history = "timeline"
    i.text_only = has(TEXT_ONLY, text)
    i.proceed = has(CONTINUE, text)
    i.listing = has(
        r"几张|有哪些|所有工单|列出|清单|列表|多少[张个]|我的工单|我提交的|全部工单", text
    )
    negative = has(rf"(?:{AVOID})[^，。！？]{{0,9}}(?:{CREATE}|建|提|动|发|开单|提交)", text)
    i.create = (
        has(CREATE, text)
        and not negative
        and not i.text_only
        and not has(
            r"(怎么|如何|能否|可以不可以|可不可以|怎样)(?:自行|自己)?(?:提单|报修|报障|建单|创建|新建)",
            text,
        )
    )
    if not i.create and not i.text_only and has(r"怎么报修|如何报修|如何建单|怎么提单", text):
        i.listing = False
    if not i.target and not tk and not i.risks:
        candidates = memory.get("candidates", [])
        selected = select_candidate(text, candidates)
        if selected:
            i.target = selected
            i.continuation = True
            if memory.get("topic") == "VPN" and has("登录|掉线|断线", text):
                i.keyword = "VPN 登录" if "登录" in text else "VPN"
        elif not i.keyword and (has(REFER, text) or i.priority or i.history or i.text_only):
            i.target = memory.get("selected")
            i.number = memory.get("number") if not i.target else None
            i.continuation = bool(i.target or i.number or memory.get("waiting"))
        if i.continuation:
            waiting = memory.get("waiting")
            i.proceed |= waiting == "choose" and not (i.create or i.text_only)
            i.keyword = i.keyword or memory.get("topic")
            if waiting in ("priority", "edit") and i.priority and not negative:
                i.create = True
                i.text = (memory.get("symptom", "") + " " + text).strip()
    i.lookup = bool(
        i.target
        or i.number
        or i.create
        or i.proceed
        or i.listing
        or (i.keyword and has(STATUS, text))
    )
    if i.text_only and not (
        i.target
        or i.number
        or i.proceed
        or i.listing
        or has(r"原单|上次|之前|先查|查一下|帮我查|查下", text)
    ):
        i.lookup = False
    i.advice = bool(
        has(SOP, text)
        or (
            not i.lookup
            and not i.risks
            and not i.text_only
            and (i.keyword or has(r"过期|无声|连不上|报错|打不开|无法|听不", text))
        )
    )
    if has(r"仅查|只查", text) and not has("手册", text):
        i.advice = False
    if i.advice and not (
        i.target
        or i.number
        or i.create
        or i.proceed
        or i.listing
        or has(r"原单|工单|我的.*单", text)
    ):
        i.lookup = False
    return i


@dataclass
class Facts:
    listing: dict | None = None
    keyword: str | None = None
    detail: dict | None = None
    number: dict | None = None
    timeline: dict | None = None
    recent: dict | None = None
    risks: dict | None = None
    sop: list[dict] | None = None
    guidance: Guidance | None = None
    calls: list[Read] = field(default_factory=list)

    def target(self, i: Intent) -> int | None:
        if i.target:
            return i.target
        if self.listing and not self.listing["more"]:
            refs = self.listing["records"]
            if i.number:
                refs = [r for r in refs if r["ticketNo"] == i.number]
            if len(refs) == 1 and not i.listing:
                return refs[0]["id"]
        return None


def plan(i: Intent, f: Facts) -> list[Read]:
    """Calls possible *now*. A single pass cannot anticipate a later candidate's ID."""
    if i.invalid or i.ambiguous:
        return []
    if i.risks:
        return [Overdue(page=i.page)] if f.risks is None else []
    if i.number:
        if not f.number:
            return [Lookup(mode="number", ticket_no=i.number)]
        if not (i.history or i.summary or i.create or i.proceed):
            return []
        if not f.listing:
            return [Lookup(mode="find", page=1)]
    calls = []
    # If the employee already supplied a numeric ID, check the existing ticket first.
    if i.create and i.target and not i.continuation and not f.detail:
        return [Lookup(mode="detail", ticket_id=i.target)]
    if i.create and f.detail and f.detail["status"] != "CLOSED":
        return []
    if (
        not i.number
        and not f.listing
        and ((i.create and i.keyword) or (not i.target and i.lookup and (i.keyword or i.listing)))
    ):
        calls.append(Lookup(mode="find", keyword=i.keyword, page=i.page))
    target = f.target(i)
    if target and not f.detail:
        calls.append(Lookup(mode="detail", ticket_id=target))
    if i.create and not f.listing and not i.keyword and f.detail:
        kw = topic_of(f.detail["title"]) or f.detail["title"][:32]
        if kw:
            calls.append(Lookup(mode="find", keyword=kw, page=1))
    if target and i.history and not (f.recent or f.timeline):
        calls.append(History(ticket_id=target, mode=i.history))
    if i.advice and f.sop is None:
        calls.append(SearchSop(query=i.text[:600]))
    return calls
