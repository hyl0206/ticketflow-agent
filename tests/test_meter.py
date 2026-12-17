"""No-network accounting tests: per-request holds, restart and failure paths."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from eval.meter import MODEL, Budget, MeteredClient, charge
from ticketflow_agent.client import Failure

ARGS = {"model": MODEL, "max_output_tokens": 1200, "store": False}


def sample():
    return SimpleNamespace(
        model=MODEL,
        service_tier="default",
        status="completed",
        usage=SimpleNamespace(
            input_tokens=1500,
            output_tokens=36,
            input_tokens_details=SimpleNamespace(cached_tokens=1024),
        ),
    )


def test_balance_survives_restart_and_concurrent_writers(tmp_path):
    file = tmp_path / "meter.sqlite"
    budget = Budget(file, 2)
    ref = budget.reserve("first", "A", "multi")
    budget.settle(ref, sample(), 10.5)
    with pytest.raises(ValueError):
        budget.settle(ref, sample(), 10.5)
    assert budget.rows("first")[0]["cost_nano_usd"] == 476 * 750 + 1024 * 75 + 36 * 4500
    with pytest.raises(ValueError):
        Budget(file, 30)

    def attempt(i):
        try:
            return Budget(file, 2).reserve("next", str(i), "single")
        except Failure as exc:
            assert exc.code == "USD_CAP"
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(x is not None for x in pool.map(attempt, range(4))) == 1
    assert Budget(file, 2).rows("next")[0]["status"] == "reserved"


@pytest.mark.parametrize(
    "counts", [(400001, 1, 1), (1, 2, 0), (1, 1, -1), (100, 0, 1201), (True, 0, 0)]
)
def test_invalid_counters(counts):
    with pytest.raises(ValueError):
        charge(*counts)


def fake_client(tmp_path, create):
    sdk = SimpleNamespace(responses=SimpleNamespace(create=create))
    client = MeteredClient(sdk, Budget(tmp_path / "b.db", 2), "trial")
    client.case_id = "sample"
    client.strategy = "single"
    return client


@pytest.mark.parametrize(
    "reason", ["timeout", "cancellation", "no-usage", "tier", "mismatch", "incomplete"]
)
async def test_interrupted_or_invalid_response_stops_further_charges(tmp_path, reason):
    attempts = []

    async def create(**kwargs):
        assert kwargs["service_tier"] == "default"
        attempts.append(1)
        r = sample()
        if reason == "timeout":
            raise TimeoutError
        if reason == "cancellation":
            raise asyncio.CancelledError
        if reason == "no-usage":
            r.usage = None
        if reason == "tier":
            r.service_tier = "priority"
        if reason == "mismatch":
            r.model = "wrong"
        if reason == "incomplete":
            r.status = reason
        return r

    client = fake_client(tmp_path, create)
    if reason == "incomplete":
        assert (await client.responses.create(**ARGS)).status == reason
    else:
        with pytest.raises(asyncio.CancelledError if reason == "cancellation" else Failure):
            await client.responses.create(**ARGS)
    with pytest.raises(Failure):
        await client.responses.create(**ARGS)
    assert len(attempts) == 1
    record = client.budget.rows("trial")[0]
    assert record["status"] == ("incomplete" if reason == "incomplete" else "uncertain")
    if reason != "incomplete":
        assert record["cost_nano_usd"] == 10**9


@pytest.mark.parametrize(
    "override",
    [
        {"tools": [{"type": "web_search"}]},
        {"model": "other"},
        {"store": True},
        {"max_output_tokens": 1400},
    ],
)
async def test_no_unpriced_calls(tmp_path, override):
    client = fake_client(tmp_path, None)
    with pytest.raises(Failure):
        await client.responses.create(**(ARGS | override))
    assert client.budget.rows("trial") == []
