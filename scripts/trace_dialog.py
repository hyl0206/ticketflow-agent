"""Reproduce an offline, sanitized trace. Does not call OpenAI or an external server."""

import asyncio
import json
import tempfile
from pathlib import Path

import httpx
from asgi_lifespan import LifespanManager

from ticketflow_agent.api import create_app
from ticketflow_agent.config import Settings
from ticketflow_agent.sandbox import Sandbox


async def trace():
    records = []
    with tempfile.TemporaryDirectory() as d:
        service = create_app(
            Settings(model_mode="mock", data_dir=d),
            transport=Sandbox().transport,
            observer=records.append,
        )
        async with (
            LifespanManager(service),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=service),
                base_url="http://agent.test",
                headers={"Authorization": "Bearer demo-A"},
            ) as agent,
        ):
            for sid, text in [
                ("one", "看看 104 的进度"),
                ("follow", "上次 VPN 又出问题了，别重复建。"),
                ("follow", "掉线那张"),
            ]:
                r = await agent.post(f"/sessions/{sid}/messages", json={"text": text})
                r.raise_for_status()
                print(text, "→", r.json()["answer"])
    assert [r["outcome"] for r in records] == ["status", "choose", "guide_reopen"]
    return {"source": "mock planner + synthetic Java over HTTPX MockTransport", "records": records}


if __name__ == "__main__":
    path = Path("docs/evidence/m2-dialog.json")
    path.write_text(
        json.dumps(asyncio.run(trace()), ensure_ascii=False, indent=2) + "\n", encoding="utf8"
    )
