"""Strict model input and intentionally small, validated Java projections."""

import re
from datetime import datetime
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

type TicketId = Annotated[int, Field(strict=True, gt=0, le=2**63 - 1)]
type PageNo = Annotated[int, Field(strict=True, gt=0, le=2**31 - 1)]
type Status = Literal["OPEN", "ASSIGNED", "PROCESSING", "RESOLVED", "CLOSED"]
type Priority = Literal["LOW", "MEDIUM", "HIGH", "URGENT"]
type Role = Literal["USER", "AGENT", "ADMIN"]


def check_number(value: str) -> str:
    if not re.fullmatch(r"TK[0-9]{8}[0-9A-F]{6}", value):
        raise ValueError("无效单号")
    datetime.strptime(value[2:10], "%Y%m%d")
    return value


type TicketNo = Annotated[str, AfterValidator(check_number)]


def java_length(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, hide_input_in_errors=True)


class Lookup(Strict):
    """本人标题查找、数字详情或单号状态。只能选择一种。"""

    mode: Literal["find", "detail", "number"]
    keyword: str | None = None
    ticket_id: TicketId | None = None
    ticket_no: TicketNo | None = None
    page: PageNo | None = None

    @model_validator(mode="after")
    def exclusive(self):
        if (self.mode == "detail") != (self.ticket_id is not None):
            raise ValueError("详情须且仅须数字 ID")
        if (self.mode == "number") != (self.ticket_no is not None):
            raise ValueError("按号须且仅须 TK 单号")
        if self.mode != "find" and (self.keyword is not None or self.page is not None):
            raise ValueError("只有列表可带关键词和页码")
        if self.keyword is not None:
            if not self.keyword.strip() or java_length(self.keyword) > 200:
                raise ValueError("非法标题关键词")
        return self


class History(Strict):
    """本人已核验的数字工单，查询最近重开或处理日志。"""

    ticket_id: TicketId
    mode: Literal["recent", "timeline"]


class Overdue(Strict):
    """查看本人未首次开始且已到期的当前页。"""

    page: PageNo


class SearchSop(Strict):
    """检索合成 IT 手册。仅传当前脱敏症状。"""

    query: str = Field(min_length=1, max_length=600)

    @field_validator("query")
    @classmethod
    def meaningful(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("症状不能为空")
        return value


TOOLS = {
    "lookup_mine": Lookup,
    "ticket_history": History,
    "list_overdue": Overdue,
    "search_sop": SearchSop,
}
type Read = Lookup | History | Overdue | SearchSop


def tool_name(tool: Read) -> str:
    return next(k for k, v in TOOLS.items() if type(tool) is v)


class Projection(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="ignore", hide_input_in_errors=True)


class Actor(Projection):
    id: TicketId
    roles: list[Role] = Field(min_length=1)

    @property
    def personal(self) -> bool:
        return set(self.roles) == {"USER"}

    @property
    def may_create(self) -> bool:
        return bool({"USER", "ADMIN"}.intersection(self.roles))


class NumberStatus(Projection):
    ticketNo: TicketNo
    status: Status


class TicketRef(NumberStatus):
    id: TicketId
    creatorId: TicketId
    title: str = Field(min_length=1)


class Detail(TicketRef):
    description: str
    version: int = Field(ge=0)


class Operation(Projection):
    operationType: Literal[
        "CREATE",
        "ASSIGN",
        "STATUS_CHANGE",
        "PRIORITY_CHANGE",
        "UPDATE",
        "RESOLVE",
        "CLOSE",
        "REOPEN",
    ]


def iso_time(value: str) -> str:
    if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?", value):
        raise ValueError("需要无偏移的 UTC 本地时间")
    datetime.fromisoformat(value)
    return value


type UtcTime = Annotated[str, AfterValidator(iso_time)]


class Reopen(Projection):
    lastReopenedAt: UtcTime | None


class Risk(Projection):
    id: TicketId
    ticketNo: TicketNo
    status: Literal["OPEN", "ASSIGNED"]
    priority: Priority
    deadline: UtcTime


class Page[T](Projection):
    records: list[T] = Field(max_length=100)
    pageNum: PageNo
    pageSize: int = Field(ge=1, le=100)
    total: int = Field(ge=0)
    pages: int = Field(ge=0)


class Draft(Strict):
    title: str
    description: str
    priority: Priority

    @model_validator(mode="after")
    def content(self):
        for value, limit in ((self.title, 200), (self.description, 10000)):
            if not value.strip() or java_length(value) > limit:
                raise ValueError("请检查标题和描述的 Java 长度")
        return self

    def fingerprint(self) -> str:
        import hashlib

        sha = hashlib.sha256()
        for value in ("v1", self.title, self.description, self.priority):
            data = value.encode("utf-8")
            sha.update(len(data).to_bytes(4, "big"))
            sha.update(data)
        return sha.hexdigest()


class DecisionBody(Strict):
    decision: Literal["approve", "cancel"]


class Receipt(NumberStatus):
    id: TicketId
    creatorId: TicketId
