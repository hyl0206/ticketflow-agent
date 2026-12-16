"""Cases written during the independent review, outside the 12 + 48 fixture scores."""

import json
import sqlite3

import httpx
import pytest

from ticketflow_agent.client import Failure, TicketFlow
from ticketflow_agent.config import Settings
from ticketflow_agent.contracts import Lookup
from ticketflow_agent.dialog import parse
from ticketflow_agent.privacy import scrub
from ticketflow_agent.retrieval import Knowledge
from ticketflow_agent.sandbox import response
from ticketflow_agent.telemetry import Trace

from .conftest import serve
from .test_m2 import tell
from .test_m4 import CREATE, submit


@pytest.mark.parametrize(
    "example",
    [
        "密码：ab",
        "口令为我的私密内容",
        "otp=5",
        "API_KEY=localplaceholder",
        "验证码 6742",
        "Bearer credential",
        "token: short",
        "a@example.org",
    ],
)
def test_secrets_do_not_survive(example):
    assert "[已隐藏]" in scrub(example)
    assert parse(example, {}).target is None


async def test_large_numeric_id_and_no_otp_as_id(java, api):
    java.tickets[100001] = {**java.tickets[105], "id": 100001}
    assert "#100001" in (await tell(api, "帮我查一下 100001 的状态"))["answer"]
    assert java.requests[-1][1] == "tickets/100001"
    await tell(api, "验证码为 100001", sid="new")
    assert java.requests[-1][1] == "auth/me"


async def test_ambiguous_decision_body_cannot_create(api, java):
    r = await tell(api, CREATE)
    path = "/approvals/" + r["approval_id"] + "/decision"
    for data in [
        b'{"decision":"cancel","decision":"approve"}',
        b'{"decision":"approve","other":NaN}',
        b'{"decision":"\\ud800"}',
        b'{"decision":"approve"}' + b" " * 32768,
    ]:
        bad = await api.post(path, content=data, headers={"Content-Type": "application/json"})
        assert bad.status_code == 422
    assert (await api.post(path + "?x=1", json={"decision": "approve"})).status_code == 422
    assert not java.posts
    good = await submit(api, r)
    assert good.headers["cache-control"] == "no-store"


async def test_edit_each_field_and_recheck(java, api):
    a = await tell(api, CREATE)
    b = await tell(api, "标题改成：北门门禁卡读卡失败")
    assert b.get("draft", {}).get("title") == "北门门禁卡读卡失败"
    c = await tell(api, "把描述改为：今天早上刷卡后亮红灯，无法进门。")
    assert c["draft"] == {**b["draft"], "description": "今天早上刷卡后亮红灯，无法进门。"}
    for old in (a, b):
        assert (await submit(api, old)).json()["outcome"] == "invalidated"
    assert len([r for _, r in java.requests if "creatorId" in r]) == 3
    assert not java.posts
    assert (await submit(api, c)).json()["outcome"] == "created"
    assert java.posts[0]["payload"] == c["draft"]


@pytest.mark.parametrize(
    "text",
    [
        "打印机显示 E101 验证码过期",
        "视频会议别人能听见我，我听不见他们",
        "VPN 登录验证码过期，错误码 E1010",
        "邮箱登录失败 E101",
    ],
)
def test_do_not_apply_sop_to_wrong_device_or_direction(text):
    kb = Knowledge()
    assert not kb.ground(text, kb.search(text)).citation


async def test_numeric_detail_malformed_and_shortcuts_disabled(settings, java):
    settings.allow_role_shortcuts = False
    async with serve(java, settings) as api:
        for text in ["我的首响逾期情况", "查 TK20261020ABCDEF"]:
            assert (await tell(api, text))["outcome"] == "scope_limited"
        await tell(api, "看看 TK20260231ABCDEF")
        assert all(p == "auth/me" for _, p in java.requests)
        r = await tell(api, "104 和 105 两个单，都看一下")
        assert r["outcome"] == "clarify"


async def test_unknown_blocks_even_if_ledger_snapshot_unusable(api, java, settings):
    r = await tell(api, CREATE)
    # Test-only damage to an isolated copy. Simulate a missing/corrupt snapshot.
    with sqlite3.connect(settings.data_dir / "actions.sqlite") as db:
        db.execute("DROP TRIGGER keep_snapshot")
        db.execute("UPDATE approvals SET payload='{}'")
    assert (await submit(api, r)).json()["outcome"] == "unknown"
    assert not java.posts


async def test_disallowed_list_never_returns_other_actor():
    async def adapter(request):
        if request.url.path.endswith("/me"):
            return response({"id": 7, "roles": ["USER"]})
        return response(
            {
                "pageNum": 1,
                "pageSize": 10,
                "pages": 1,
                "total": 1,
                "records": [
                    {
                        "id": 201,
                        "creatorId": 8,
                        "title": "other actor",
                        "status": "OPEN",
                        "ticketNo": "TK20261020ABCDEF",
                    }
                ],
            }
        )

    async with httpx.AsyncClient(
        base_url="http://test", transport=httpx.MockTransport(adapter)
    ) as http:
        trace = Trace()
        c = TicketFlow(http, "demo-A", Settings(), trace)
        await c.authenticate()
        with pytest.raises(Failure, match="denied"):
            await c.read(Lookup(mode="find"))
        assert "other actor" not in json.dumps(trace.export("denied"))


async def test_denied_if_acls_change_during_recovery(java, settings):
    java.fault = "lost_response"
    original = java.create

    def change_role(req, uid, roles):
        try:
            return original(req, uid, roles)
        finally:
            java.roles["A"] = ["AGENT"]

    java.create = change_role
    settings.recovery_backoff = 0.01
    async with serve(java, settings) as api:
        r = await tell(api, CREATE)
        assert (await submit(api, r)).json()["outcome"] == "unknown"
        assert len(java.posts) == 1
        assert (await submit(api, r)).status_code == 403


async def test_oversized_chunks_rejected_without_consuming_rest(java, api):
    sent = []

    async def chunks():
        for block in range(8):
            sent.append(block)
            yield b"a" * 16385

    reply = await api.post(
        "/sessions/bounded/messages",
        content=chunks(),
        headers={"Content-Type": "application/json"},
    )
    assert reply.status_code == 422 and len(sent) == 2 and not java.requests


async def test_new_hardware_topic_checks_only_its_own_title(java, api):
    reply = await tell(api, "我的键盘有多枚按键失灵，按 MEDIUM 报修。")
    assert reply["outcome"] == "pending"
    assert "键盘" in reply["draft"]["title"]
    assert not java.posts


async def test_duplicate_content_type_rejected_before_authentication(java, api):
    reply = await api.post(
        "/sessions/bounded/messages",
        json={"text": "最近那张"},
        headers=[("Content-Type", "application/json"), ("Content-Type", "text/plain")],
    )
    assert reply.status_code == 422 and not java.requests
