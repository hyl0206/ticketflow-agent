"""Kill only an expendable test worker after real D20 commit; recover using a new process."""

import argparse
import asyncio
import json
import multiprocessing
import os
import tempfile
from pathlib import Path

import httpx
from asgi_lifespan import LifespanManager

from ticketflow_agent.api import create_app
from ticketflow_agent.approvals import Ledger
from ticketflow_agent.config import Settings
from ticketflow_agent.telemetry import digest
from ticketflow_agent.workflow import thread_for

from .check_delivery import counts
from .lab import D20, Lab, check

T0 = 1792576800.0


class CrashTransport(httpx.AsyncHTTPTransport):
    def __init__(self, pipe):
        super().__init__(trust_env=False, retries=0)
        self.pipe = pipe

    async def handle_async_request(self, request):
        response = await super().handle_async_request(request)
        if request.method == "POST" and request.url.path == "/api/tickets":
            await response.aread()
            check(response.status_code == 201, "Expected real first creation")
            self.pipe.send(
                {
                    "status": response.status_code,
                    "trace_id": response.headers["X-Trace-Id"],
                    "key_hash": digest(request.headers["Idempotency-Key"]),
                    "ticket_id": response.json()["data"]["id"],
                }
            )
            # This transport only runs in a spawned worker for the isolated test stack.
            os._exit(73)
        return response


async def perform(directory, url, account, offset, pipe):
    config = Settings(
        java_base_url=url,
        model_mode="mock",
        data_dir=directory,
        recovery_backoff=0.02,
        audit_enabled=False,
    )
    audit = []
    transport = CrashTransport(pipe) if offset == 0 else None
    app = create_app(config, transport=transport, observer=audit.append, clock=lambda: T0 + offset)
    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://agent.test",
            headers=account.headers(),
        ) as api,
    ):
        if offset == 0:
            proposed = await api.post(
                "/sessions/worker/messages", json={"text": "北门门禁刷卡不开，按 HIGH 报修。"}
            )
            handle = proposed.json()["approval_id"]
        else:
            ledger = Ledger(Path(directory) / "actions.sqlite", clock=lambda: T0 + offset)
            entry = ledger.active(thread_for(account.id, "worker"))
            check(
                entry.state == "EXECUTING" and entry.attempts == 1, "Missing durable first attempt"
            )
            handle = entry.opaque
        result = await api.post(f"/approvals/{handle}/decision", json={"decision": "approve"})
        check(result.status_code == 200, "Unexpected recovery failure")
        pipe.send(
            {
                "outcome": result.json()["outcome"],
                "posts": [req for r in audit for req in r["http"] if req["op"] == "create"],
            }
        )


def isolated_worker(*args):
    asyncio.run(perform(*args))


def worker(directory, lab, offset):
    ctx = multiprocessing.get_context("spawn")
    rx, tx = ctx.Pipe(duplex=False)
    process = ctx.Process(
        target=isolated_worker, args=(directory, lab.url, lab.accounts["A"], offset, tx)
    )
    process.start()
    tx.close()
    process.join(45)
    if process.is_alive():
        process.terminate()
        process.join()
        raise TimeoutError("Disposable worker did not finish")
    check(process.exitcode == (73 if offset == 0 else 0), "Unexpected worker exit")
    observed = rx.recv()
    rx.close()
    return {"exit_code": process.exitcode, **observed}


def experiment(lab, offset):
    lab.users()
    owner = lab.accounts["A"].id
    before = counts(lab, owner)
    with tempfile.TemporaryDirectory() as directory:
        interrupted = worker(directory, lab, 0)
        resumed = worker(directory, lab, offset)
    after = counts(lab, owner)
    delta = {k: after[k] - before[k] for k in after}
    check(set(delta.values()) == {1}, "New business rows must be exactly one")
    if offset < 120:
        check(resumed["outcome"] == "replayed" and len(resumed["posts"]) == 1, "Replay missing")
        replay = resumed["posts"][0]
        check(
            replay["status"] == 200
            and replay["ticket_id"] == interrupted["ticket_id"]
            and replay["key_hash"] == interrupted["key_hash"]
            and replay["replayed"],
            "Wrong replay",
        )
    else:
        check(
            resumed["outcome"] == "unknown" and not resumed["posts"],
            "Window elapsed but request resent",
        )
    return {
        "simulated_elapsed_seconds": offset,
        "first_process": interrupted,
        "new_process": resumed,
        "mysql_delta": delta,
    }


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("--java", type=Path, required=True)
    cli.add_argument("--private", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    lab = Lab(args.java, args.private)
    try:
        data = {
            "java": D20,
            "model": "mock",
            "fault": "real test process exits after Java 201; virtual elapsed time",
            "experiments": [experiment(lab, n) for n in (10, 180)],
        }
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(data, indent=2) + "\n", encoding="utf8")
        print(
            [
                (e["simulated_elapsed_seconds"], e["new_process"]["outcome"], e["mysql_delta"])
                for e in data["experiments"]
            ]
        )
    finally:
        lab.close()


if __name__ == "__main__":
    main()
