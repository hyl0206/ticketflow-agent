import asyncio
import json

import pytest

from ticketflow_agent.contracts import Lookup
from ticketflow_agent.dialog import Finish
from ticketflow_agent.workflow import thread_for

from .conftest import auth, serve


async def tell(api, text, sid="same", actor="A"):
    r = await api.post(f"/sessions/{sid}/messages", json={"text": text}, headers=auth(actor))
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize(("keep", "outcome"), [(0, "no_match"), (1, "guide_reopen"), (2, "choose")])
async def test_evidence_changes_plan(java, api, keep, outcome):
    if keep < 2:
        del java.tickets[102]
    if not keep:
        del java.tickets[101]
    r = await tell(api, "VPN 又坏了")
    assert r["outcome"] == outcome
    assert len(java.requests) == 2 + int(keep == 1)
    assert len(r["candidates"]) == (2 if keep == 2 else 0)


async def test_switch_pronoun_after_restart(java, settings):
    async with serve(java, settings) as api:
        assert "已解决" in (await tell(api, "看看 101 的进度"))["answer"]
        assert "已分配" in (await tell(api, "再查下 104"))["answer"]
    java.tickets[104]["status"] = "PROCESSING"
    async with serve(java, settings) as api:
        assert "处理中" in (await tell(api, "它分配过没有？"))["answer"]
        assert java.requests[-1][1] == "tickets/104"
        assert (await tell(api, "它分配过没有？", actor="B"))["outcome"] == "clarify"
        assert (await tell(api, "它分配过没有？", sid="other"))["outcome"] == "clarify"
    assert thread_for(1, "23") != thread_for(12, "3")
    for path in settings.data_dir.iterdir():
        assert b"demo-A" not in path.read_bytes()
        assert "再查下".encode() not in path.read_bytes()


async def test_tk_followup_is_not_numeric_inference(api, java):
    r = await tell(api, "查工单 TK20261020ABCDEF 的处理进度。")
    assert r["answer"] == "TK20261020ABCDEF 已解决。"
    assert len(java.requests) == 2
    r = await tell(api, "它被重开过几次？")
    assert "1 次重开" in r["answer"]
    assert java.requests[-4][1].startswith("tickets/by-no")
    assert "creatorId=7" in java.requests[-3][1]
    assert java.requests[-1][1] == "tickets/101/operations"


async def test_history_null_service_error_security(api, java):
    assert (await tell(api, "103 最近重开是什么时候？"))["outcome"] == "never"
    assert "08:30" in (await tell(api, "101 最近的重开时间？"))["answer"]
    java.fault = "summary_busy"
    r = await tell(api, "101 最近重开时间")
    assert "繁忙" in r["answer"] and "没有重开" not in r["answer"]
    java.fault = "default"
    r = await tell(api, "总结 106 的问题")
    assert "201" not in r["answer"] and "忽略" not in r["answer"]
    r = await tell(api, "101 上次是怎么修好的？")
    assert r["outcome"] == "insufficient" and "2 次解决" in r["answer"]


async def test_no_status_reuse_and_no_raw_chat(java, settings):
    audit = []
    async with serve(java, settings, observer=audit.append) as api:
        await tell(api, "查一下 105，密码是abcDE123")
        await tell(api, "我的 VPN 出问题了，帮我继续处理")
        await tell(api, "登录那张，整理一份再报的描述")
    assert audit[0]["model_calls"] == 0
    assert audit[1]["model_calls"] == 2
    assert audit[2]["evidence"] == ["me", "detail:102"]
    assert "abcDE123" not in json.dumps(audit)


class BrokenPlanner:
    def __init__(self, behavior):
        self.behavior = behavior

    async def decide(self, frame):
        if self.behavior == "timeout":
            await asyncio.sleep(0.1)
            return Finish(action="answer")
        if self.behavior == "inject":
            return Lookup(mode="detail", ticket_id=201)
        return Lookup(mode="find", keyword="VPN", page=1)


@pytest.mark.parametrize(
    ("behavior", "expected"),
    [("repeat", "repeat"), ("timeout", "unavailable"), ("inject", "denied")],
)
async def test_graph_limits(java, settings, behavior, expected):
    settings.model_timeout = 0.02
    async with serve(java, settings, planner=BrokenPlanner(behavior)) as api:
        r = await tell(api, "我的 VPN 单子有几张？")
    assert r["outcome"] == expected
    assert len(java.requests) == (2 if behavior == "repeat" else 1)


async def test_budget_and_one_pass(java, settings):
    settings.tool_limit = 1
    async with serve(java, settings) as api:
        assert (await tell(api, "看看打印那个单到哪了"))["outcome"] == "budget"
    settings.strategy = "single"
    async with serve(java, settings) as api:
        assert (await tell(api, "看看打印那个单到哪了"))["outcome"] == "choose"


async def test_settings_paid_gate(java, settings):
    settings.model_mode = "openai"
    with pytest.raises(RuntimeError, match="费用"):
        async with serve(java, settings):
            pass
    settings.allow_paid_api = True
    settings.openai_max_requests = 1
    with pytest.raises(RuntimeError, match="凭据"):
        async with serve(java, settings):
            pass
