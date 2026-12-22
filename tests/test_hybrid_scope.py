"""Exercise intent boundaries through the API with the offline planner and a fresh sandbox."""

import sqlite3
from contextlib import closing
from urllib.parse import parse_qs, urlsplit

import pytest

from .conftest import serve
from .test_m2 import tell


@pytest.fixture
async def hybrid(java, settings):
    settings.strategy = "hybrid"
    async with serve(java, settings) as api:
        yield api
    # None of these scenarios includes a separate approval decision.
    assert not java.posts and not java.outbox


def assert_no_preview(reply, settings):
    assert reply["outcome"] not in {"pending", "created", "replayed"}
    assert not reply.get("approval_id") and not reply.get("expires_at")
    with closing(sqlite3.connect(settings.data_dir / "actions.sqlite")) as db:
        assert db.execute("SELECT COUNT(*) FROM approvals").fetchone() == (0,)


@pytest.mark.parametrize(
    "text",
    [
        "门禁一直亮红灯，请别按 HIGH 报修。",
        "耳机只有左边有声音，暂时不要帮我建单，优先级 HIGH。",
        "门禁刷不开，我应该按 HIGH 报修吗？",
        "键盘不断断连，如何按 MEDIUM 提单？",
        "假如门禁明天又坏了，就按 HIGH 报修。",
        "同事说：“门禁刷不开，请按 HIGH 报修。”",
        "门禁刷不开，按 HIGH 还是 URGENT 报修？",
        "键盘失灵和耳机没声音，请分别按 HIGH 报修。",
    ],
)
async def test_no_preview_for_unclear_or_non_authorizing_intent(hybrid, settings, text):
    reply = await tell(hybrid, text)
    assert_no_preview(reply, settings)


async def test_text_draft_does_not_open_approval(hybrid, settings):
    reply = await tell(hybrid, "北门门禁卡读不出来，按 HIGH 只写报修草稿。")
    assert reply["outcome"] == "draft"
    assert "门禁" in reply["draft"]["description"]
    assert_no_preview(reply, settings)


async def test_missing_priority_has_to_be_supplied_by_the_user(hybrid, settings):
    reply = await tell(hybrid, "蓝牙连接一直断开，请帮我报修。")
    assert reply["outcome"] == "priority"
    assert_no_preview(reply, settings)
    ready = await tell(hybrid, "用 LOW。")
    assert ready["outcome"] == "pending"
    assert ready["draft"]["priority"] == "LOW"
    assert "蓝牙" in ready["draft"]["description"]


@pytest.mark.parametrize(
    ("ticket", "outcome"),
    [(103, "active"), (104, "active"), (105, "active"), (101, "guide_reopen")],
)
async def test_existing_ticket_status_governs_request(hybrid, settings, java, ticket, outcome):
    reply = await tell(hybrid, f"工单 {ticket} 的故障还在，请按 HIGH 重新报修。")
    assert reply["outcome"] == outcome
    assert ("GET", f"tickets/{ticket}") in java.requests
    assert_no_preview(reply, settings)


@pytest.mark.parametrize(
    ("text", "topic", "priority"),
    [
        ("楼下门禁卡刷不上，请按 HIGH 报修。", "门禁", "HIGH"),
        ("门禁识别失败，请按 HIGH 报修。", "门禁", "HIGH"),
        ("耳机右声道持续爆音，按 MEDIUM 新建工单。", "耳机", "MEDIUM"),
    ],
)
async def test_clear_request_checks_own_tickets_before_preview(hybrid, java, text, topic, priority):
    reply = await tell(hybrid, text)
    assert reply["outcome"] == "pending" and reply["approval_id"]
    assert reply["draft"]["priority"] == priority
    assert topic in reply["draft"]["description"]
    lookups = [
        parse_qs(urlsplit(path).query)
        for method, path in java.requests
        if method == "GET" and urlsplit(path).path == "tickets"
    ]
    assert len(lookups) == 1
    assert lookups[0]["creatorId"] == ["7"]
    assert lookups[0]["keyword"] == [topic]
    assert lookups[0]["pageNum"] == ["1"]
