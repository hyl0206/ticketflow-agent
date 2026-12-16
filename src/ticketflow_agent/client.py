"""Only this adapter knows the D20 HTTP contract. One instance per authenticated turn."""

import asyncio
import re
import time
from typing import Any

import httpx
from pydantic import BaseModel, TypeAdapter, ValidationError

from .config import Settings
from .contracts import (
    Actor,
    Detail,
    Draft,
    History,
    Lookup,
    NumberStatus,
    Operation,
    Overdue,
    Page,
    Receipt,
    Reopen,
    Risk,
    TicketRef,
)
from .privacy import excerpt
from .telemetry import Trace, digest, safe_param

ROOT = "/api/tickets"
OPERATIONS = TypeAdapter(list[Operation])


class Failure(Exception):
    """A safe error category, independent of server-supplied messages."""

    def __init__(self, outcome: str, code: str = "", retry_after: int | None = None):
        self.outcome, self.code, self.retry_after = outcome, code, retry_after
        super().__init__(outcome)

    def explain(self) -> str:
        if self.code == "SUMMARY_BUSY":
            return "重开摘要服务繁忙，暂时无法核实，请稍后再查。"
        return {
            "denied": "工单不存在或当前身份无法访问。",
            "scope_limited": "当前身份无法用这个接口核实本人范围，请提供数字工单 ID 或标题。",
            "reauth": "身份无效或过期，请重新登录。",
            "rate_limited": f"请求过于频繁，请{'等待 ' + str(self.retry_after) + ' 秒后' if self.retry_after else '稍后'}再试。",
            "invalid": "参数不符合工单接口要求，请核对后再试。",
            "budget": "已达到本轮调用上限，剩余信息尚未核实。",
            "repeat": "相同查询已执行，已停止重复调用。",
            "conflict": "请求内容或工单版本发生冲突，请核对。",
            "unknown": "提交结果待核实，请勿重复建单。",
            "unavailable": "暂时无法核实结果，请稍后再试。",
        }.get(self.outcome, "无法安全完成本次操作，请核对输入。")


def project[T: BaseModel](schema: type[T], data: Any) -> T:
    try:
        return schema.model_validate(data)
    except (ValueError, TypeError):
        raise Failure("unavailable", "BAD_RESPONSE") from None


def classify(status: int, code: str, after: int | None) -> Failure:
    outcome = {
        400: "invalid",
        401: "reauth",
        403: "denied",
        404: "denied",
        409: "conflict",
        429: "rate_limited",
    }.get(status, "unavailable")
    if code == "TICKET_CONFLICT":
        outcome = "unavailable"
    return Failure(outcome, code, after)


class TicketFlow:
    def __init__(self, http: httpx.AsyncClient, token: str, settings: Settings, trace: Trace):
        self.http, self._token, self.settings, self.trace = http, token, settings, trace
        self._actor: Actor | None = None
        self.details: dict[int, dict] = {}
        self.reads = 0

    @property
    def actor(self) -> Actor:
        if not self._actor:
            raise Failure("reauth")
        return self._actor

    async def _request(
        self,
        path: str,
        op: str,
        *,
        params: dict | None = None,
        body: dict | None = None,
        key: str | None = None,
    ) -> tuple[Any, httpx.Response]:
        method = "GET" if body is None else "POST"
        headers = {"Authorization": "Bearer " + self._token}
        if method == "POST":
            if path != ROOT or not key or not self.actor.may_create:
                raise Failure("denied")
            headers["Idempotency-Key"] = key
        elif op != "me":
            if self.reads >= self.settings.read_limit:
                raise Failure("budget")
            self.reads += 1
        entry: dict = {"method": method, "op": op}
        if key:
            entry["key_hash"] = digest(key)
        self.trace.http.append(entry)
        start = time.monotonic()
        try:
            async with asyncio.timeout(self.settings.http_timeout):
                r = await self.http.request(
                    method, path, params=params, headers=headers, json=body, follow_redirects=False
                )
            entry["status"] = r.status_code
            trace_id = r.headers.get("X-Trace-Id", "")
            if re.fullmatch(r"[a-fA-F0-9]{32}", trace_id):
                entry["trace_id"] = trace_id
            obj = r.json()
            if not isinstance(obj, dict) or type(obj.get("code")) is not int:
                raise ValueError
            if r.status_code not in ((200,) if body is None else (200, 201)):
                if obj["code"] != r.status_code:
                    raise ValueError
                code = obj.get("errorCode")
                if not isinstance(code, str) or not re.fullmatch("[A-Z_]{2,60}", code):
                    code = "UPSTREAM_ERROR"
                entry["code"] = code
                after = r.headers.get("Retry-After", "")
                seconds = int(after) if re.fullmatch(r"[0-9]{1,9}", after) else None
                if seconds is not None:
                    entry["retry_after"] = seconds
                raise classify(r.status_code, code, seconds)
            if obj["code"] != 0 or obj.get("data") is None:
                raise ValueError
            self.trace.evidence.append(op)
            return obj["data"], r
        except (httpx.HTTPError, TimeoutError, OSError):
            entry["code"] = "TRANSPORT"
            raise Failure("unavailable", "TRANSPORT") from None
        except (ValueError, TypeError):
            entry["code"] = "BAD_RESPONSE"
            raise Failure("unavailable", "BAD_RESPONSE") from None
        finally:
            entry["elapsed_ms"] = round((time.monotonic() - start) * 1000, 3)

    async def authenticate(self) -> Actor:
        if not re.fullmatch(r"[A-Za-z0-9._~+/=-]{1,8192}", self._token):
            raise Failure("reauth")
        self._actor = None
        data, _ = await self._request("/api/auth/me", "me")
        self._actor = project(Actor, data)
        return self.actor

    def _check_shortcut(self):
        if not self.actor.personal or not self.settings.allow_role_shortcuts:
            raise Failure("scope_limited")

    def _owned(self, item: TicketRef) -> dict:
        if item.creatorId != self.actor.id:
            raise Failure("denied")
        return {
            "id": item.id,
            "title": excerpt(item.title, 100),
            "status": item.status,
            "ticketNo": item.ticketNo,
        }

    async def detail(self, ticket_id: int) -> dict:
        if ticket_id not in self.details:
            data, _ = await self._request(f"{ROOT}/{ticket_id}", f"detail:{ticket_id}")
            row = project(Detail, data)
            if row.id != ticket_id:
                raise Failure("unavailable", "BAD_RESPONSE")
            ref = self._owned(row)
            self.details[ticket_id] = {
                **ref,
                "version": row.version,
                "symptom": excerpt(row.description),
            }
        return self.details[ticket_id]

    async def read(self, call: Lookup | History | Overdue) -> dict:
        actor = self.actor
        if isinstance(call, Lookup):
            if call.mode == "detail":
                if call.ticket_id is None:
                    raise Failure("invalid")
                return await self.detail(call.ticket_id)
            if call.mode == "number":
                if call.ticket_no is None:
                    raise Failure("invalid")
                self._check_shortcut()
                data, _ = await self._request(
                    f"{ROOT}/by-no/{call.ticket_no}/status", "number:" + digest(call.ticket_no)
                )
                row = project(NumberStatus, data)
                if row.ticketNo != call.ticket_no:
                    raise Failure("unavailable", "BAD_RESPONSE")
                return row.model_dump()
            params = {"creatorId": actor.id, "pageNum": call.page or 1, "pageSize": 10}
            if call.keyword is not None:
                params["keyword"] = call.keyword
            data, _ = await self._request(
                ROOT, "find:" + safe_param(call.keyword or "*"), params=params
            )
            page = project(Page[TicketRef], data)
            if page.pageNum != params["pageNum"]:
                raise Failure("unavailable", "BAD_RESPONSE")
            items = [self._owned(row) for row in page.records]
            # Never return a broader, role-union aggregate to a non-personal actor.
            return {
                "records": items,
                "page": page.pageNum,
                "more": page.pages > page.pageNum,
                **({"total": page.total} if actor.personal else {}),
            }
        if isinstance(call, Overdue):
            self._check_shortcut()
            data, _ = await self._request(
                ROOT + "/sla-risks",
                f"risks:{call.page}",
                params={"pageNum": call.page, "pageSize": 10},
            )
            page = project(Page[Risk], data)
            if page.pageNum != call.page:
                raise Failure("unavailable", "BAD_RESPONSE")
            return {"page": call.page, "records": [i.model_dump() for i in page.records]}
        await self.detail(call.ticket_id)
        if call.mode == "recent":
            data, _ = await self._request(
                f"{ROOT}/{call.ticket_id}/reopen-summary", f"recent:{call.ticket_id}"
            )
            return project(Reopen, data).model_dump()
        data, _ = await self._request(
            f"{ROOT}/{call.ticket_id}/operations", f"history:{call.ticket_id}"
        )
        try:
            events = [o.operationType for o in OPERATIONS.validate_python(data, strict=True)]
        except ValidationError:
            raise Failure("unavailable", "BAD_RESPONSE") from None
        return {
            "reopened": events.count("REOPEN"),
            "resolved": events.count("RESOLVE"),
            "last": events[-1] if events else None,
            "steps": events[-12:],
        }

    async def create(self, draft: Draft, key: str) -> tuple[str, dict]:
        """Not a tool. Invoked only with a snapshot claimed by the execution service."""
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", key):
            raise Failure("invalid", "INVALID_IDEMPOTENCY_KEY")
        data, r = await self._request(ROOT, "create", body=draft.model_dump(), key=key)
        replay = r.headers.get("Idempotency-Replayed")
        if (r.status_code, replay) not in ((201, "false"), (200, "true")):
            raise Failure("unknown", "BAD_RECEIPT")
        receipt = project(Receipt, data)
        if receipt.creatorId != self.actor.id or (
            r.status_code == 201 and receipt.status != "OPEN"
        ):
            raise Failure("unknown", "BAD_RECEIPT")
        self.trace.http[-1].update({"replayed": replay == "true", "ticket_id": receipt.id})
        return ("replayed" if replay == "true" else "created"), receipt.model_dump(
            exclude={"creatorId"}
        )
