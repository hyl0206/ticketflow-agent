"""Real Java delivery with a deliberate post-commit response loss, never on a user DB."""

import argparse
import asyncio
import hashlib
import json
import tempfile
import time
from pathlib import Path

import httpx
from asgi_lifespan import LifespanManager

from ticketflow_agent.api import create_app
from ticketflow_agent.config import Settings
from ticketflow_agent.contracts import Draft
from ticketflow_agent.telemetry import digest

from .lab import D20, Lab, check


class LossProxy(httpx.AsyncBaseTransport):
    def __init__(self):
        self.upstream = httpx.AsyncHTTPTransport(retries=0, trust_env=False)
        self.observed = []

    async def aclose(self):
        await self.upstream.aclose()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        r = await self.upstream.handle_async_request(request)
        if request.method != "POST" or request.url.path != "/api/tickets":
            return r
        await r.aread()
        data = r.json()["data"]
        key = request.headers["Idempotency-Key"]
        self.observed.append(
            {
                "status": r.status_code,
                "trace_id": r.headers["X-Trace-Id"],
                "replayed": r.headers["Idempotency-Replayed"],
                "id": data["id"],
                "ticketNo": data["ticketNo"],
                "key_hash": digest(key),
                "body_hash": hashlib.sha256(request.content).hexdigest()[:16],
                "request_hash": Draft.model_validate_json(request.content).fingerprint()[:16],
                "drop": not self.observed,
            }
        )
        if len(self.observed) == 1:
            check(r.status_code == 201, "First Java create failed")
            await r.aclose()
            raise httpx.ReadTimeout("deliberately dropped after Java 201")
        return r


async def send(lab: Lab):
    proxy = LossProxy()
    traces = []
    with tempfile.TemporaryDirectory() as directory:
        settings = Settings(java_base_url=lab.url, model_mode="mock", data_dir=directory)
        app = create_app(settings, transport=proxy, observer=traces.append)
        async with (
            LifespanManager(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://agent.test",
                headers=lab.accounts["A"].headers(),
            ) as api,
        ):

            async def message(text):
                r = await api.post("/sessions/repro/messages", json={"text": text})
                return r.json()

            first = await message("上次 VPN 又出问题了，别重复建。")
            check(first["outcome"] == "choose" and not proxy.observed, "Expected no early write")
            second = await message(
                "登录那张。还是报 E101 验证码过期，校时后换了新码重试也失败。查一下手册，如果上次已关闭就按 HIGH 新建。"
            )
            check(second["outcome"] == "pending" and not proxy.observed, "Expected a preview")
            check(
                second["citations"] == ["KB-01"] and second["draft"]["priority"] == "HIGH",
                "Wrong preview",
            )
            path = "/approvals/" + second["approval_id"] + "/decision"
            responses = await asyncio.gather(
                *(api.post(path, json={"decision": "approve"}) for _ in range(2))
            )
            check(
                all(r.json()["outcome"] == "replayed" for r in responses),
                "Unexpected replay outcome",
            )
            check(len({r.json()["ticket"]["id"] for r in responses}) == 1, "Mismatched receipt")
    observed = proxy.observed
    check([r["status"] for r in observed] == [201, 200], "Expected a single recovery")
    check([r["replayed"] for r in observed] == ["false", "true"], "Incorrect replay headers")
    for key in ("key_hash", "body_hash", "request_hash", "ticketNo", "id"):
        check(observed[0][key] == observed[1][key], "Divergent replay")
    return observed, traces, second["draft"]


def counts(lab, owner):
    row = lab.sql(f"""SELECT
      (SELECT COUNT(*) FROM ticket WHERE creator_id={owner}),
      (SELECT COUNT(*) FROM ticket_operation_log l JOIN ticket t ON t.id=l.ticket_id WHERE t.creator_id={owner} AND l.operation_type='CREATE'),
      (SELECT COUNT(*) FROM ticket_outbox WHERE recipient_id={owner} AND event_type='TICKET_CREATED'),
      (SELECT COUNT(*) FROM ticket_creation WHERE actor_id={owner} AND operation='CREATE_TICKET');""")
    return dict(
        zip(
            ["tickets", "create_audit", "created_outbox", "idempotency"],
            map(int, row.split()),
            strict=True,
        )
    )


def verify(lab: Lab):
    lab.seed()
    owner = lab.accounts["A"].id
    before = counts(lab, owner)
    observed, traces, draft = asyncio.run(send(lab))
    after = counts(lab, owner)
    delta = {k: v - before[k] for k, v in after.items()}
    check(set(delta.values()) == {1}, "Business evidence did not increase exactly once")
    ticket = observed[0]["id"]
    db_digest = lab.sql(
        f"SELECT LOWER(LEFT(HEX(request_hash),16)) FROM ticket_creation WHERE ticket_id={ticket};"
    )
    check(db_digest == observed[0]["request_hash"], "Java and Python fingerprints differ")
    final = lab.call("GET", f"tickets/{ticket}", "A")
    check(all(final[k] == v for k, v in draft.items()), "Persisted draft differs")
    deadline = time.monotonic() + 25
    notification_count = 0
    while time.monotonic() < deadline:
        notification_count = int(
            lab.sql(
                f"SELECT COUNT(*) FROM notification WHERE ticket_id={ticket} AND recipient_id={owner} AND notification_type='TICKET_CREATED';"
            )
        )
        if notification_count:
            break
        time.sleep(0.25)
    check(notification_count == 1, "No unique notification observed")
    inbox = lab.call("GET", "notifications?pageNum=1&pageSize=100", "A")
    check(
        sum(n["ticketId"] == ticket and n["type"] == "TICKET_CREATED" for n in inbox["records"])
        == 1,
        "Notification API response incorrect",
    )
    return {
        "java": D20,
        "stack": "isolated MySQL 8.4 / Redis 7.4 / RabbitMQ 4.2",
        "model": "mock",
        "fault": "proxy discards the actual 201 on first successful commit",
        "concurrent_approvals": 2,
        "before": before,
        "after": after,
        "delta": delta,
        "draft_matches_java": True,
        "request_hash_matches_java": True,
        "notifications_for_new_ticket": notification_count,
        "inbox_verified": True,
        "proxy_observed": observed,
        "agent_traces": traces,
    }


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("--java", type=Path, required=True)
    cli.add_argument("--private", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    lab = Lab(args.java, args.private)
    try:
        data = verify(lab)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
        print(data["delta"], "notifications", data["notifications_for_new_ticket"])
    finally:
        lab.close()


if __name__ == "__main__":
    main()
