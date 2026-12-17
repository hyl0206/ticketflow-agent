"""Check the actual Responses SDK serializer and decoder with no network connection."""

import json

import pytest

from ticketflow_agent.client import Failure
from ticketflow_agent.planner import GPT

from .conftest import serve
from .test_m2 import tell
from .test_m4 import CREATE, VPN_FIRST, VPN_NEXT, submit
from .test_responses import CALL, END, REASON, fake_sdk, fixture, frame


def tool(ref: str, name: str = "lookup_mine", **params):
    if name == "lookup_mine":
        params = {"keyword": None, "ticket_id": None, "ticket_no": None, "page": None, **params}
    return {
        **CALL,
        "id": "fc_" + ref,
        "call_id": "call_" + ref,
        "name": name,
        "arguments": json.dumps(params, ensure_ascii=False),
    }


def message(value):
    content = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return {**END, "content": [{**END["content"][0], "text": content}]}


# An invented title and claimed fix must be rejected by extractive rendering.
DRAFT = {
    "action": "draft",
    "title": "VPN 伪造的结论",
    "description": "已确认设备彻底修好",
    "priority": "URGENT",
}


async def test_responses_dynamic_then_approved_recovery(java, settings):
    turns = [
        [REASON, tool("one", mode="find", keyword="VPN", page=1)],
        [END],
        [tool("two", mode="find", keyword="VPN 登录", page=1)],
        [tool("three", mode="detail", ticket_id=102)],
        [tool("four", name="search_sop", query="VPN 登录 E101 验证码过期")],
        [message(DRAFT)],
    ]
    requests = []

    async def respond(req):
        requests.append(json.loads(req.content))
        return fixture(turns[len(requests) - 1])

    settings.openai_max_requests = len(turns)
    settings.allow_paid_api = True
    java.fault = "lost_response"
    async with (
        fake_sdk(respond) as sdk,
        serve(java, settings, planner=GPT(settings, sdk)) as api,
    ):
        assert (await tell(api, VPN_FIRST))["outcome"] == "choose"
        proposal = await tell(api, VPN_NEXT)
        assert proposal["outcome"] == "pending" and not java.posts
        assert proposal["draft"]["priority"] == "HIGH"
        assert proposal["citations"] == ["KB-01"]
        assert "伪造" not in proposal["draft"]["title"]
        assert "修好" not in proposal["draft"]["description"]
        result = (await submit(api, proposal)).json()
        assert result["outcome"] == "replayed"
        assert java.posts[0] == java.posts[1]
        assert len(java.outbox) == 1
    assert len(requests) == 6
    assert len(requests[2]["input"]) == 1
    ids = [x["call_id"] for x in requests[-1]["input"] if x.get("type") == "function_call_output"]
    assert ids == ["call_two", "call_three", "call_four"]
    for value in ("creatorId", "assigneeId", "demo-A", "ticketNo", proposal["approval_id"]):
        assert value not in json.dumps(requests)


async def test_single_batch_structured_output(java, settings):
    seen = []
    lookup = tool("single", mode="find", keyword="门禁")
    batch = {
        "calls": [{"name": lookup["name"], "arguments": json.loads(lookup["arguments"])}],
        "finish": DRAFT,
    }

    async def respond(req):
        seen.append(json.loads(req.content))
        return fixture([message(batch)])

    settings.openai_max_requests = 1
    settings.allow_paid_api = True
    settings.strategy = "single"
    async with (
        fake_sdk(respond) as sdk,
        serve(java, settings, planner=GPT(settings, sdk)) as api,
    ):
        proposal = await tell(api, CREATE)
        assert proposal["outcome"] == "pending"
        assert not java.posts
    assert len(seen) == 1 and "tools" not in seen[0]
    schema = seen[0]["text"]["format"]["schema"]
    assert schema["required"] == ["calls", "finish"]
    assert "title" in schema["$defs"]["Finish"]["required"]


@pytest.mark.parametrize(
    ("text", "responses", "expected", "reads"),
    [
        (CREATE, [[message(DRAFT)]], "clarify", 0),
        ("VPN 登录 E101，查下手册", [[CALL]], "denied", 0),
        (VPN_FIRST, [[CALL], [tool("again", mode="find", keyword="VPN")]], "repeat", 1),
        (VPN_FIRST, [[tool("unbound", mode="detail", ticket_id=201)]], "denied", 0),
    ],
)
async def test_hostile_or_skipped_steps_fail_closed(
    java, settings, text, responses, expected, reads
):
    async def respond(req):
        return fixture(responses.pop(0))

    settings.openai_max_requests = len(responses)
    settings.allow_paid_api = True
    async with (
        fake_sdk(respond) as sdk,
        serve(java, settings, planner=GPT(settings, sdk)) as api,
    ):
        r = await tell(api, text)
        assert r["outcome"] == expected
        assert len(java.requests) == reads + 1 and not java.posts and "approval_id" not in r


@pytest.mark.parametrize(
    "value", ['{"action":"answer","action":"draft"}', '{"action":"draft","description":"\\ud800"}']
)
async def test_ambiguous_or_invalid_output(settings, value):
    async def respond(req):
        return fixture([message(value)])

    settings.openai_max_requests = 1
    settings.allow_paid_api = True
    async with fake_sdk(respond) as sdk:
        with pytest.raises(Failure, match="invalid"):
            await GPT(settings, sdk).decide(frame())


@pytest.mark.parametrize(
    "name,args",
    [
        ("submit", {"mode": "find", "keyword": "门禁"}),
        ("lookup_mine", {"query": "门禁"}),
        ("lookup_mine", {"mode": "detail", "ticket_id": 101, "page": 1}),
        ("search_sop", {"query": "工单", "creatorId": 7}),
        ("lookup_mine", '{"mode":"find"}'),
    ],
)
async def test_batch_rejects_unknown_or_mismatched_read(settings, name, args):
    async def respond(request):
        body = json.loads(request.content)
        schema = body["text"]["format"]["schema"]
        assert len(schema["properties"]["calls"]["items"]["anyOf"]) == 4
        slots = json.loads(body["input"][0]["content"])
        assert slots["intent"]["lookup"]
        assert not slots["intent"]["create"]
        return fixture([message({"calls": [{"name": name, "arguments": args}], "finish": DRAFT})])

    settings.allow_paid_api = True
    settings.openai_max_requests = 1
    async with fake_sdk(respond) as sdk:
        with pytest.raises(Failure, match="invalid"):
            await GPT(settings, sdk).batch(frame())
