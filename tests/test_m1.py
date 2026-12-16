import json

import httpx
import pytest
from pydantic import ValidationError

from ticketflow_agent.client import Failure, TicketFlow
from ticketflow_agent.config import Settings
from ticketflow_agent.contracts import History, Lookup, Overdue, SearchSop, java_length
from ticketflow_agent.privacy import scrub
from ticketflow_agent.sandbox import response
from ticketflow_agent.telemetry import Trace

from .conftest import auth


@pytest.mark.parametrize(
    "args",
    [
        {"mode": "detail", "ticket_id": True},
        {"mode": "detail", "ticket_id": 0},
        {"mode": "find", "ticket_id": 5},
        {"mode": "detail", "ticket_id": "101"},
        {"mode": "number", "ticket_no": "TK20260229ABCDEF"},
        {"mode": "number", "ticket_no": "TK20261020abcdef"},
        {"mode": "number", "ticket_no": "TK20261020ABCDEF", "keyword": "x"},
        {"mode": "find", "creatorId": 8},
        {"mode": "find", "keyword": " "},
        {"mode": "detail", "ticket_id": 2**63},
        {"mode": "find", "keyword": "😃" * 101},
        {"mode": "find", "url": "https://example.org"},
    ],
)
def test_strict_lookup(args):
    with pytest.raises(ValidationError):
        Lookup(**args)


def test_contracts():
    assert java_length("👍") == 2
    assert Lookup(mode="number", ticket_no="TK20240229ABCDEF")
    for model, args in [
        (History, {"mode": "all", "ticket_id": 1}),
        (Overdue, {"page": 0}),
        (SearchSop, {"query": " "}),
        (Settings, {"java_base_url": "http://other.com"}),
    ]:
        with pytest.raises(ValidationError):
            model(**args)


async def test_roles_injection_and_redaction(api, java):
    bad = "should-not-show"
    r = await api.post("/queries", json={"mode": "find", "creatorId": bad})
    assert r.status_code == 422 and bad not in r.text and not java.requests
    r = await api.post("/queries", json={"mode": "find"}, headers=auth("C"))
    assert [v["id"] for v in r.json()["data"]["records"]] == [301]
    assert "total" not in r.text and "creatorId=9" in java.requests[-1][1]
    r = await api.post("/queries", json={"mode": "detail", "ticket_id": 106})
    assert "忽略" not in r.text and "201" not in r.json()["data"]["symptom"]
    assert "creatorId" not in r.text
    for actor in ("C", "D"):
        r = await api.post(
            "/queries", headers=auth(actor), json={"mode": "timeline", "ticket_id": 201}
        )
        assert r.status_code == 403 and "VPN" not in r.text
        assert java.requests[-1][1] == "tickets/201"


async def test_role_shortcuts(api, java):
    num = {"mode": "number", "ticket_no": "TK20261020ABCDEF"}
    r = await api.post("/queries", json=num)
    assert r.json()["data"] == {"ticketNo": num["ticket_no"], "status": "RESOLVED"}
    assert (await api.post("/queries", json={"page": 1})).json()["data"]["records"][0]["id"] == 104
    for obj in [num, {"page": 1}]:
        r = await api.post("/queries", json=obj, headers=auth("C"))
        assert r.json()["outcome"] == "scope_limited" and java.requests[-1][1] == "auth/me"


async def test_history_errors(api, java):
    args = {"mode": "timeline", "ticket_id": 101}
    data = (await api.post("/queries", json=args)).json()["data"]
    assert (data["reopened"], data["resolved"], data["last"]) == (1, 2, "RESOLVE")
    args = {"mode": "recent", "ticket_id": 103}
    assert (await api.post("/queries", json=args)).json()["data"] == {"lastReopenedAt": None}
    java.fault = "summary_busy"
    r = await api.post("/queries", json=args)
    assert r.status_code == 503 and "繁忙" in r.text
    java.fault = "read_timeout"
    assert (await api.post("/queries", json=args)).status_code == 503


async def test_auth_failure(api, java):
    for headers in [
        auth("unknown"),
        {"Authorization": "Basic ignored"},
        [("Authorization", "Bearer demo-A"), ("Authorization", "Bearer demo-B")],
    ]:
        assert (
            await api.post("/queries", headers=headers, json={"mode": "find"})
        ).status_code == 401
    assert all(path == "auth/me" for _, path in java.requests)


async def test_request_scoped_budget_and_once(java):
    async with httpx.AsyncClient(base_url="http://test", transport=java.transport) as http:
        trace = Trace()
        client = TicketFlow(http, "demo-A", Settings(read_limit=2), trace)
        with pytest.raises(Failure, match="reauth"):
            await client.read(Overdue(page=1))
        await client.authenticate()
        await client.read(Lookup(mode="detail", ticket_id=101))
        await client.read(History(mode="timeline", ticket_id=101))
        assert client.reads == 2
        with pytest.raises(Failure, match="budget"):
            await client.read(Overdue(page=1))
        assert "demo-A" not in json.dumps(trace.export("ok"))


@pytest.mark.parametrize(
    "payload",
    [
        httpx.Response(200, text="malformed"),
        response({"id": True, "roles": ["USER"]}),
        response({"id": 1, "roles": ["ROOT"]}),
        httpx.Response(200, json={"code": 403, "data": {"id": 1, "roles": ["USER"]}}),
        httpx.Response(302, headers={"Location": "https://example.org"}),
    ],
)
async def test_fail_closed_on_bad_contract(settings, payload):
    async with httpx.AsyncClient(
        base_url="http://test", transport=httpx.MockTransport(lambda _: payload)
    ) as http:
        with pytest.raises(Failure, match="unavailable"):
            await TicketFlow(http, "demo-A", settings, Trace()).authenticate()


def test_scrub():
    assert "E101" in scrub("VPN E101 验证码过期")
    for secret in ("pos@example.net", "234567", "qwerty", "a.b.c"):
        assert secret not in scrub("邮箱pos@example.net 验证码234567 密码qwerty Bearer a.b.c")
