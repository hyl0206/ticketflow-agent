"""Additional language failure probes kept separate from the supplied evaluation labels."""

import sqlite3

import pytest

from ticketflow_agent.retrieval import Knowledge

from .conftest import serve
from .test_m2 import tell
from .test_m4 import submit

DRAFT = "我的门禁卡今天刷不开北门，先帮我写个工单草稿。"
SEND = "请把刚才的草稿按 HIGH 提交。"


@pytest.mark.parametrize(
    "qualifier",
    [
        "如何校时并用新码重试？",
        "还没校时，也没重试。",
        "我没有校时，应该换新验证码吗？",
        "我想先校时，然后用新码重试。",
        "已校时，但是还没换新码重试。",
        "同事建议我校时后换了新码重试，我尚未尝试。",
    ],
)
def test_do_not_invent_actions(qualifier):
    kb = Knowledge()
    q = "VPN 登录 E101 验证码过期。" + qualifier
    result = kb.ground(q, kb.search(q))
    assert result.citation == "KB-01"
    assert "已尝试过" not in result.message


@pytest.mark.parametrize(
    "qualifier",
    [
        "已经校时，换了新验证码还是失败。",
        "校时后换了新码重试也失败。",
    ],
)
def test_keep_positive_facts(qualifier):
    kb = Knowledge()
    q = "VPN 登录 E101 验证码过期。" + qualifier
    assert "已尝试过" in kb.ground(q, kb.search(q)).message


@pytest.mark.parametrize("condition", ["账号没有锁定", "账户未锁定", "账号并未冻结"])
def test_negated_stop_condition(condition):
    kb = Knowledge()
    q = "VPN E101，" + condition + "，怎么办？"
    assert kb.ground(q, kb.search(q)).outcome == "advice"


async def test_text_draft_to_submission_needs_new_lookup_and_approval(java, settings):
    async with serve(java, settings) as api:
        d = await tell(api, DRAFT)
        assert d["outcome"] == "draft"
        assert "approval_id" not in d
        assert d["draft"]["description"] == "我的门禁卡今天刷不开北门"
        with sqlite3.connect(settings.data_dir / "actions.sqlite") as c:
            assert not c.execute("SELECT COUNT(*) FROM approvals").fetchone()[0]
    async with serve(java, settings) as api:
        p = await tell(api, SEND)
        assert p["outcome"] == "pending"
        assert p["draft"] == {**d["draft"], "priority": "HIGH"}
        assert len([path for _, path in java.requests if "creatorId=" in path]) == 1
        assert not java.posts
        assert (await submit(api, p)).json()["outcome"] == "created"


async def test_text_promotion_asks_for_priority(java, api):
    await tell(api, DRAFT)
    p = await tell(api, "把刚才的草稿提交")
    assert p["outcome"] == "priority" and "approval_id" not in p
    p = await tell(api, "用 MEDIUM")
    assert p["outcome"] == "pending"
    assert "刷不开北门" in p["draft"]["description"]
    assert not java.posts


async def test_draft_visibility_across_identities_and_sessions(api, java):
    await tell(api, DRAFT)
    for kwargs in ({"actor": "B"}, {"sid": "another"}):
        result = await tell(api, SEND, **kwargs)
        assert result["outcome"] == "clarify"
        assert "北门" not in str(result) and "draft" not in result
    assert not java.posts


async def test_new_active_ticket_during_promotion_blocks_approval(api, java):
    await tell(api, DRAFT)
    java.tickets[105]["title"] = "北门门禁故障"
    r = await tell(api, SEND)
    assert r["outcome"] == "active" and "approval_id" not in r
    assert not java.posts


@pytest.mark.parametrize(
    "follow", ["这份草稿先不要提交", "这份草稿怎么提交？", "刚才的草稿不要报修", "我确认了"]
)
async def test_no_promotion_from_non_authorizing_text(api, java, follow):
    await tell(api, DRAFT)
    r = await tell(api, follow)
    assert "approval_id" not in r and not java.posts


async def test_no_promotion_after_topic_change_or_incomplete_past_report(api, java):
    await tell(api, DRAFT)
    await tell(api, "查一下 105")
    assert (await tell(api, SEND))["outcome"] == "clarify"
    await tell(api, "102 那张只写一份草稿")
    r = await tell(api, SEND)
    assert r["outcome"] == "clarify" and "approval_id" not in r
    assert not java.posts


async def test_an_overlong_draft_requires_explicit_restatement(api, java):
    detail = "我的门禁故障，" + "白天也刷不开北门" * 26 + "，帮我写一份草稿。"
    old = await tell(api, detail)
    assert old["outcome"] == "draft" and len(old["draft"]["description"]) > 160
    actual = await tell(api, SEND)
    assert actual["outcome"] == "clarify"
    assert not java.posts


async def test_conversion_never_reuses_priority_from_another_subject(api, java):
    first = await tell(api, "我的门禁卡刷不开北门，按 HIGH 只写草稿。")
    assert first["outcome"] == "draft" and first["draft"]["priority"] == "HIGH"
    converted = await tell(api, "提交刚才的草稿")
    assert converted["outcome"] == "pending"
    assert converted["draft"]["priority"] == "HIGH"
    await submit(api, converted, "cancel")
    await tell(api, "我的键盘空格键一直按不动，只写草稿。")
    r = await tell(api, "提交刚才的草稿")
    assert r["outcome"] == "priority" and "approval_id" not in r and not java.posts


async def test_negated_condition_does_not_hide_subsequent_warning(api):
    r = await tell(api, "VPN E101，刚才账号没有锁定，现在显示账号已锁定。")
    assert r["outcome"] == "stop" and "停止" in r["answer"]
