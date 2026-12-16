"""Real AsyncOpenAI SDK, network replaced by an in-memory transport."""

import json

import httpx
import pytest
from openai import AsyncOpenAI

from ticketflow_agent.client import Failure
from ticketflow_agent.dialog import Facts, parse
from ticketflow_agent.planner import GPT, Conversation, Frame, decode, functions
from ticketflow_agent.telemetry import Trace

from .conftest import serve
from .test_m2 import tell


def fixture(output, status="completed"):
    return httpx.Response(
        200,
        json={
            "id": "resp_mock",
            "object": "response",
            "created_at": 42,
            "model": "local",
            "output": output,
            "status": status,
            "usage": {
                "input_tokens": 14,
                "output_tokens": 5,
                "total_tokens": 19,
                "input_tokens_details": {"cached_tokens": 3},
                "output_tokens_details": {"reasoning_tokens": 0},
            },
        },
    )


CALL = {
    "type": "function_call",
    "id": "fc_a",
    "call_id": "call_a",
    "status": "completed",
    "name": "lookup_mine",
    "arguments": json.dumps(
        {"mode": "find", "keyword": "VPN", "ticket_id": None, "ticket_no": None, "page": 1}
    ),
}
REASON = {"type": "reasoning", "id": "rs_a", "summary": [], "encrypted_content": "dummy"}
END = {
    "type": "message",
    "role": "assistant",
    "id": "msg_a",
    "status": "completed",
    "content": [
        {
            "type": "output_text",
            "annotations": [],
            "text": json.dumps(
                {"action": "clarify", "title": None, "description": None, "priority": None}
            ),
        }
    ],
}


def fake_sdk(transport):
    return AsyncOpenAI(
        api_key="local-test-placeholder",
        max_retries=0,
        base_url="https://mock.invalid/v1",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(transport), trust_env=False),
    )


def frame():
    return Frame(parse("帮我看看 VPN 工单", {}), Facts(), [], Conversation(), Trace())


async def test_official_responses_protocol(java, settings):
    requests = []
    audit = []

    async def respond(request):
        assert request.url.path == "/v1/responses"
        requests.append(json.loads(request.content))
        return fixture([REASON, CALL] if len(requests) == 1 else [END])

    settings.openai_max_requests = 2
    settings.allow_paid_api = True
    async with fake_sdk(respond) as sdk:
        planner = GPT(settings, sdk)
        async with serve(java, settings, planner=planner, observer=audit.append) as api:
            result = await tell(api, "帮我把上次 VPN 那张继续办下去，口令abcXYZ")
        assert result["outcome"] == "choose"
        with pytest.raises(Failure, match="budget"):
            await planner.decide(frame())
    assert len(requests) == 2
    a, b = requests
    assert a["store"] is False and a["parallel_tool_calls"] is False
    assert a["model"] == settings.openai_model
    assert [o["type"] for o in b["input"][1:]] == [
        "reasoning",
        "function_call",
        "function_call_output",
    ]
    assert b["input"][-1]["call_id"] == "call_a"
    assert b["input"][1]["encrypted_content"] == "dummy"
    for denied in ("abcXYZ", "demo-A", "creatorId", "assigneeId", "Idempotency-Key"):
        assert denied not in json.dumps(requests)
    assert (
        audit[0]["model_calls"] == 2
        and audit[0]["input_tokens"] == 28
        and audit[0]["cached_tokens"] == 6
    )


def test_tool_contracts_and_output_validation():
    assert {t["name"] for t in functions()} == {
        "lookup_mine",
        "ticket_history",
        "list_overdue",
        "search_sop",
    }
    for t in functions():
        schema = t["parameters"]
        assert t["strict"] and schema["additionalProperties"] is False
        assert set(schema["required"]) == set(schema["properties"])
    for name, args in [
        ("create_ticket", "{}"),
        ("lookup_mine", '{"mode":"find","creatorId":8}'),
        ("list_overdue", '{"page":1,"page":2}'),
        ("search_sop", "not json"),
    ]:
        with pytest.raises(Failure):
            decode(name, args)


@pytest.mark.parametrize(
    "variant", ["refusal", "two", "incomplete", "rate", "malformed", "unknown"]
)
async def test_refusal_and_failure_never_schedule_writes(settings, variant):
    async def respond(request):
        if variant == "rate":
            return httpx.Response(429, json={"error": {"message": "busy"}})
        if variant == "refusal":
            return fixture([{**END, "content": [{"type": "refusal", "refusal": "no"}]}])
        if variant == "incomplete":
            return fixture([END], "incomplete")
        if variant == "two":
            return fixture([CALL, CALL])
        if variant == "unknown":
            return fixture([{**CALL, "name": "create_ticket"}])
        return fixture([{**CALL, "arguments": "{"}])

    settings.allow_paid_api = True
    settings.openai_max_requests = 1
    async with fake_sdk(respond) as sdk:
        with pytest.raises(Failure):
            await GPT(settings, sdk).decide(frame())
