"""Exercise hybrid routing with the real SDK serializer and a local transport."""

import json

import pytest

from ticketflow_agent.planner import GPT

from .conftest import serve
from .test_m2 import tell
from .test_m4 import CREATE, VPN_FIRST, VPN_NEXT, submit
from .test_responses import END, fake_sdk, fixture
from .test_sdk_review import tool

NEW_TOPIC = "OA 审批页面一直转圈，请按 HIGH 报修。"


@pytest.fixture
def hybrid_settings(settings):
    settings.strategy = "hybrid"
    settings.openai_max_requests = 4
    settings.allow_paid_api = True
    return settings


async def test_no_planner_in_approval_path(java, hybrid_settings):
    async def unexpected(_):
        pytest.fail("Known request unexpectedly needed a planner")

    audit = []
    java.fault = "lost_response"
    async with (
        fake_sdk(unexpected) as sdk,
        serve(
            java, hybrid_settings, planner=GPT(hybrid_settings, sdk), observer=audit.append
        ) as api,
    ):
        assert (await tell(api, VPN_FIRST))["outcome"] == "choose"
        preview = await tell(api, VPN_NEXT)
        assert preview["outcome"] == "pending"
        assert preview["citations"] == ["KB-01"]
        assert not java.posts
        assert (await submit(api, preview)).json()["outcome"] == "replayed"
    assert len(java.posts) == 2 and java.posts[0] == java.posts[1]
    assert len(java.outbox) == 1 and all(t["model_calls"] == 0 for t in audit)
    assert "required" in audit[1]["routing"]
    assert "find:VPN 登录" in audit[1]["evidence"] and "detail:102" in audit[1]["evidence"]


async def test_sdk_extracts_verbatim_subject_only(java, hybrid_settings):
    requests = []

    async def extract(req):
        requests.append(json.loads(req.content))
        return fixture([tool("topic", mode="find", keyword="OA", page=1)])

    audit = []
    async with (
        fake_sdk(extract) as sdk,
        serve(
            java, hybrid_settings, planner=GPT(hybrid_settings, sdk), observer=audit.append
        ) as api,
    ):
        preview = await tell(api, NEW_TOPIC)
        assert preview["outcome"] == "pending"
        assert "OA" in preview["draft"]["title"]
        assert preview["draft"]["priority"] == "HIGH"
        assert not java.posts
    assert len(requests) == 1 and "原文提取" in requests[0]["instructions"]
    assert len(java.requests) == 2 and "keyword=OA" in java.requests[-1][1]
    assert "extract_topic" in audit[0]["routing"] and "OA" not in json.dumps(audit)


@pytest.mark.parametrize(
    "answer",
    [
        END,
        tool("guess", mode="find", keyword="虚构名称"),
        tool("priority", mode="find", keyword="HIGH"),
        tool("broad", mode="find"),
        tool("page", mode="find", keyword="OA", page=2),
        tool("other", mode="detail", ticket_id=201),
    ],
)
async def test_unbound_extraction_never_reads_or_previews(java, hybrid_settings, answer):
    async def propose(req):
        return fixture([answer])

    async with (
        fake_sdk(propose) as sdk,
        serve(java, hybrid_settings, planner=GPT(hybrid_settings, sdk)) as api,
    ):
        result = await tell(api, NEW_TOPIC)
    assert result["outcome"] == "clarify" and not result.get("approval_id")
    assert java.requests == [("GET", "auth/me")]


async def test_retains_dynamic_planning_for_cross_source_reads(java, hybrid_settings):
    responses = [
        tool("detail", mode="detail", ticket_id=105),
        tool("sop", name="search_sop", query="邮箱爆满收不到信"),
        END,
    ]

    async def respond(req):
        return fixture([responses.pop(0)])

    async with (
        fake_sdk(respond) as sdk,
        serve(java, hybrid_settings, planner=GPT(hybrid_settings, sdk)) as api,
    ):
        r = await tell(api, "105 进展如何？手册里有邮箱爆满收不到信的办法吗？")
    assert not responses and r["citations"] == ["KB-06"] and "#105" in r["answer"]
    assert not java.posts


@pytest.mark.parametrize("limit", ["tool_limit", "read_limit"])
async def test_required_reads_respect_existing_budgets(java, hybrid_settings, limit):
    setattr(hybrid_settings, limit, 1)
    async with serve(java, hybrid_settings) as api:
        await tell(api, VPN_FIRST)
        r = await tell(api, VPN_NEXT)
    assert r["outcome"] == "budget" and not r.get("approval_id") and not java.posts


async def test_recheck_on_revision_and_no_cross_actor_approval(java, hybrid_settings):
    async with serve(java, hybrid_settings) as api:
        first = await tell(api, CREATE)
        revised = await tell(api, "把优先级改为 LOW。")
        assert revised["draft"]["priority"] == "LOW"
        assert (await submit(api, first)).json()["outcome"] == "invalidated"
        assert (await submit(api, revised, actor="B")).status_code == 403
        assert (await submit(api, revised, choice="cancel")).json()["outcome"] == "cancelled"
    assert sum("keyword=" in p for _, p in java.requests) == 2 and not java.posts
