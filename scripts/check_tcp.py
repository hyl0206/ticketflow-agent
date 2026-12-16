"""End-to-end verification through two TCP hops and a fresh server on each phase."""

import argparse
import asyncio
import json
import socket
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import uvicorn

from ticketflow_agent.api import create_app
from ticketflow_agent.config import Settings

from .lab import D20, Lab, check


@asynccontextmanager
async def local_server(settings, traces):
    app = create_app(settings, observer=traces.append)
    config = uvicorn.Config(app, access_log=False, log_level="error", lifespan="on")
    instance = uvicorn.Server(config)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        task = asyncio.create_task(instance.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(15):
                while not instance.started:
                    if task.done():
                        raise RuntimeError("Uvicorn did not start")
                    await asyncio.sleep(0.01)
            async with httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{port}",
                trust_env=False,
                timeout=15,
            ) as api:
                yield api
        finally:
            instance.should_exit = True
            await task


async def probe(lab, root):
    settings = Settings(
        java_base_url=lab.url, data_dir=root, model_mode="mock", allow_paid_api=False
    )
    traces = []
    first, second = (lab.accounts[alias].headers() for alias in ("A", "B"))
    steps = []
    async with local_server(settings, traces) as api:
        check((await api.get("/health")).json()["backend"] == "java", "Wrong backend")
        paths = (await api.get("/openapi.json")).json()["paths"]
        check(len(paths) == 4, "Unexpected service surface")
        url = "/sessions/tcp/messages"
        payload = {"text": "我的键盘空格键卡住了，按 MEDIUM 报修。"}
        no_identity = await api.post(url, json=payload)
        check(no_identity.status_code == 401, "Anonymous access")
        response = await api.post(url, headers=first, json=payload)
        proposal = response.json()
        check(proposal["outcome"] == "pending", "No preview")
        check(response.headers.get("Cache-Control") == "no-store", "Preview could be cached")
        steps.extend(["health", "openapi", "401", "pending"])
    path = f"/approvals/{proposal['approval_id']}/decision"
    async with local_server(settings, traces) as api:
        decision = {"decision": "approve"}
        forbidden = await api.post(path, headers=second, json=decision)
        check(forbidden.status_code == 403, "Wrong actor could approve")
        duplicate = await api.post(path, headers=first, json={**decision, "priority": "HIGH"})
        check(duplicate.status_code == 422, "Decision accepted fields")
        receipt = (await api.post(path, headers=first, json=decision)).json()
        check(receipt["outcome"] == "created", "Missing receipt after server restart")
        steps.extend(["restart", "other actor 403", "field override 422", "created"])
    async with local_server(settings, traces) as api:
        cached = (await api.post(path, headers=first, json=decision)).json()
        check(cached["ticket"] == receipt["ticket"], "Changed receipt")
        follow = await api.post(
            "/queries", headers=first, json={"mode": "detail", "ticket_id": receipt["ticket"]["id"]}
        )
        check(follow.json()["data"]["status"] == "OPEN", "Java did not persist ticket")
        steps.extend(["restart", "receipt reused", "detail OPEN"])
    requests = [req for t in traces for req in t["http"]]
    writes = [req for req in requests if req["method"] == "POST"]
    check(len(writes) == 1 and writes[0]["status"] == 201, "Unexpected write count")
    check(all("trace_id" in req for req in requests), "Missing Java trace")
    data = b"".join(p.read_bytes() for p in root.glob("*") if p.is_file())
    check(
        not any(a.token.encode() in data for a in lab.accounts.values()),
        "Unexpected credential in local state",
    )
    return {
        "java": D20,
        "model": "mock",
        "transport": "HTTPX to Uvicorn and HTTPX to Spring Boot over TCP",
        "servers_started": 3,
        "steps": steps,
        "java_http": len(requests),
        "java_posts": len(writes),
        "java_response": writes[0]["status"],
        "ticket_id": receipt["ticket"]["id"],
        "same_receipt_after_restart": True,
        "java_credentials_in_state": False,
    }


def main():
    p = argparse.ArgumentParser()
    for option in ("java", "private", "out"):
        p.add_argument("--" + option, type=Path, required=True)
    args = p.parse_args()
    lab = Lab(args.java, args.private)
    try:
        lab.users()
        with tempfile.TemporaryDirectory(prefix="tf-tcp-") as tmp:
            result = asyncio.run(probe(lab, Path(tmp)))
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(result, indent=2) + "\n")
        print("Two-hop TCP verification passed, Java writes", result["java_posts"])
    finally:
        lab.close()


if __name__ == "__main__":
    main()
