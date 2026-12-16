import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from pydantic import ValidationError

from ticketflow_agent.approvals import Ledger
from ticketflow_agent.client import Failure, TicketFlow
from ticketflow_agent.contracts import Draft
from ticketflow_agent.sandbox import SimulatedCrash
from ticketflow_agent.telemetry import Trace

from .conftest import auth, serve
from .test_m2 import tell

CREATE = "我的门禁卡今天刷不开北门，按 HIGH 新建工单。"
VPN_FIRST = "上次 VPN 又出问题了，别重复建。"
VPN_NEXT = "登录那张。还是报 E101 验证码过期，校时后换了新码重试也失败。查一下手册，如果上次已关闭就按 HIGH 新建。"


class Clock:
    def __init__(self):
        self.now = 1792576800.0

    def __call__(self):
        return self.now


async def submit(api, preview, choice="approve", actor="A", **extra):
    return await api.post(
        "/approvals/" + preview["approval_id"] + "/decision",
        json={"decision": choice, **extra},
        headers=auth(actor),
    )


async def test_preview_independent_approval_and_concurrency(api, java):
    r = await tell(api, CREATE + "我确认了，直接发。")
    assert r["outcome"] == "pending" and not java.posts
    assert set(r["draft"]) == {"title", "description", "priority"}
    assert "确认" not in r["draft"]["description"]
    bad = await submit(api, r, priority="URGENT")
    assert bad.status_code == 422 and not java.posts and r["approval_id"] not in bad.text
    results = await asyncio.gather(*(submit(api, r) for _ in range(8)))
    assert len(java.posts) == len(java.outbox) == 1
    assert {resp.json()["ticket"]["id"] for resp in results} == {java.outbox[0]}
    assert java.posts[0]["payload"] == r["draft"]


async def test_other_identity_and_revocation(api, java):
    r = await tell(api, CREATE)
    denied = await submit(api, r, actor="B")
    assert denied.status_code == 403 and "门禁" not in denied.text
    assert r["approval_id"] not in denied.text
    java.roles["A"] = ["AGENT"]
    assert (await submit(api, r)).status_code == 403
    java.roles["A"] = ["USER"]
    assert (await submit(api, r)).json()["outcome"] == "denied"
    assert not java.posts


async def test_cancel_new_target_and_edit(api, java):
    one = await tell(api, CREATE)
    assert (await submit(api, one, "cancel")).json()["outcome"] == "cancelled"
    assert (await submit(api, one)).json()["outcome"] == "cancelled"
    two = await tell(api, CREATE)
    new = await tell(api, "改一下优先级，MEDIUM 就行。")
    assert new["draft"] == {**two["draft"], "priority": "MEDIUM"}
    assert (await submit(api, two)).json()["outcome"] == "invalidated"
    switched = await tell(api, "改查 104 的状态")
    assert "已分配" in switched["answer"]
    assert (await submit(api, new)).json()["outcome"] == "invalidated" and not java.posts


async def test_expiry_restart_and_no_secret_in_checkpoint(java, settings):
    clock = Clock()
    async with serve(java, settings, clock=clock) as api:
        first = await tell(api, CREATE)
    data = (settings.data_dir / "memory.sqlite").read_bytes()
    assert b"demo-A" not in data and first["approval_id"].encode() not in data
    assert first["approval_id"] not in (settings.data_dir / "audit.jsonl").read_text()
    clock.now += 300
    async with serve(java, settings, clock=clock) as api:
        assert (await submit(api, first)).json()["outcome"] == "expired"
        assert not java.posts
        r = await tell(api, CREATE)
    async with serve(java, settings, clock=clock) as api:
        assert (await submit(api, r)).json()["outcome"] == "created"
    assert len(java.posts) == 1


@pytest.mark.parametrize(
    ("fault", "outcome", "posts", "commits"),
    [
        ("lost_response", "replayed", 2, 1),
        ("pending_once", "created", 2, 1),
        ("pending_always", "unknown", 2, 0),
        ("mismatch", "conflict", 1, 0),
        ("rate_limited", "rate_limited", 1, 0),
        ("lost_rate", "unknown", 2, 1),
        ("both_lost", "unknown", 2, 1),
        ("bad_receipt", "unknown", 1, 1),
        ("number_conflict", "created", 2, 1),
    ],
)
async def test_java_faults(java, settings, fault, outcome, posts, commits):
    java.fault = fault
    settings.recovery_backoff = 0.01
    records = []
    async with serve(java, settings, observer=records.append) as api:
        r = await tell(api, CREATE)
        result = (await submit(api, r)).json()
        assert result["outcome"] == outcome
        if fault == "rate_limited":
            assert "8 秒" in result["answer"]
        if outcome == "unknown":
            assert "待核实" in result["answer"] and "ticket" not in result
            assert (await tell(api, "换个键" + CREATE))["outcome"] == "unknown"
        assert (await submit(api, r)).json()["outcome"] == outcome
    assert len(java.posts) == posts and len(java.outbox) == commits
    assert all(post == java.posts[0] for post in java.posts)
    assert all(java.operations[t] == ["CREATE"] for t in java.outbox)
    assert "demo-" not in json.dumps(records)


@pytest.mark.parametrize(
    ("elapsed", "outcome", "posts"), [(10, "replayed", 2), (120, "unknown", 1), (180, "unknown", 1)]
)
async def test_process_boundary(java, settings, elapsed, outcome, posts):
    clock = Clock()
    java.fault = "window_elapsed"
    settings.recovery_backoff = 0.01
    async with serve(java, settings, clock=clock) as api:
        r = await tell(api, CREATE)
        with pytest.raises(SimulatedCrash):
            await submit(api, r)
    clock.now += elapsed
    async with serve(java, settings, clock=clock) as api:
        res = await submit(api, r)
        assert res.json()["outcome"] == outcome
    assert len(java.posts) == posts and len(java.outbox) == 1
    assert all(post == java.posts[0] for post in java.posts)


async def test_missing_priority_text_only_and_credential_redaction(api, java):
    text = await tell(api, "102 又出现了，只替我写个新单草稿。")
    assert text["outcome"] == "draft" and "approval_id" not in text and "已关闭" in text["answer"]
    r = await tell(api, "北门门禁卡刷不开，帮我报障。")
    assert r["outcome"] == "priority" and "approval_id" not in r
    ready = await tell(api, "用 HIGH。")
    assert ready["outcome"] == "pending" and ready["draft"]["priority"] == "HIGH"
    risk = await tell(api, CREATE + "密码为Secret991")
    assert "Secret991" not in str(risk) and "approval_id" not in risk and not java.posts


async def test_disambiguate_recheck_and_pending(api, java):
    assert (await tell(api, VPN_FIRST))["outcome"] == "choose"
    second = await tell(api, VPN_NEXT)
    assert second["outcome"] == "pending"
    assert "E101" in second["draft"]["description"] and "102" in second["draft"]["description"]
    assert second["citations"] == ["KB-01"] and second["draft"]["priority"] == "HIGH"
    assert "重试一次" not in second["answer"]
    assert not java.posts
    assert (await submit(api, second)).json()["outcome"] == "created"


async def test_new_active_match_blocks_write(api, java):
    await tell(api, VPN_FIRST)
    java.tickets[206] = {**java.tickets[102], "id": 206, "status": "PROCESSING"}
    r = await tell(api, VPN_NEXT)
    assert r["outcome"] == "choose" and "approval_id" not in r
    assert any(row["id"] == 206 for row in r["candidates"])
    assert not java.posts


def test_snapshot_and_sqlite_atomic_claim(settings):
    ledger = Ledger(settings.data_dir / "ledger.sqlite")
    draft = Draft(title="工单", description="字节👍 ", priority="HIGH")
    entry = ledger.prepare("t", 7, 1, draft)
    assert ledger.prepare("t", 7, 1, draft) == entry
    changed = draft.model_copy(update={"description": "字节👍"})
    assert changed.fingerprint() != draft.fingerprint()
    with pytest.raises(Failure, match="conflict"):
        ledger.prepare("t", 7, 1, changed)
    with pytest.raises(sqlite3.IntegrityError), ledger.transaction() as conn:
        conn.execute("UPDATE approvals SET payload='rewritten'")
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: ledger.claim(entry, recover=False), range(8)))
    assert sum(won for row, won in results) == 1
    assert ledger.active("t").attempts == 1


async def test_key_mandatory_and_utf16(settings, java):
    with pytest.raises(ValidationError):
        Draft(title="👍" * 101, description="OK", priority="LOW")
    with pytest.raises(ValidationError):
        Draft(title="x", description=" \n ", priority="LOW")
    draft = Draft(title="👍" * 100, description="有意义", priority="LOW")
    async with httpx.AsyncClient(transport=java.transport, base_url="http://test") as http:
        client = TicketFlow(http, "demo-A", settings, Trace())
        await client.authenticate()
        with pytest.raises(Failure, match="invalid"):
            await client.create(draft, "")
    assert not java.posts
