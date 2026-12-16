"""Black-box ASGI replay. Only the current input is sent. Controls never enter chat."""

import asyncio
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from asgi_lifespan import LifespanManager

from ticketflow_agent.api import create_app
from ticketflow_agent.config import Settings
from ticketflow_agent.sandbox import SimulatedCrash

from .data import Case, Fixture, SimulatedTime


def visible(response):
    """Explicitly exclude the opaque handle. Only sanitized synthetic observations are recorded."""
    obj = response.json()
    return {
        "status": response.status_code,
        **{
            k: obj[k]
            for k in ("outcome", "answer", "citations", "candidates", "draft", "ticket", "run_id")
            if k in obj
        },
    }


@asynccontextmanager
async def client_for(fixture, settings, audit, clock, planner):
    app = create_app(
        settings, transport=fixture.transport, observer=audit.append, clock=clock, planner=planner
    )
    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://agent.test"
        ) as api,
    ):
        yield api


async def replay(case: Case, fixture: Fixture, settings: Settings, planner=None) -> dict:
    clock = SimulatedTime()
    audit, turns, handles = [], [], []
    elapsed = 0.0
    with tempfile.TemporaryDirectory(prefix="tf-case-") as directory:
        config = settings.model_copy(
            update={
                "java_base_url": fixture.url,
                "data_dir": Path(directory),
                "audit_enabled": False,
            }
        )

        def start():
            return client_for(fixture, config, audit, clock, planner)

        async def dispatch(api, event):
            if not event.startswith("@"):
                r = await api.post(
                    "/sessions/dialog/messages",
                    json={"text": fixture.bind(event)},
                    headers=fixture.headers(case.actor),
                )
                if handle := r.json().get("approval_id"):
                    handles.append(handle)
                return [visible(r)]
            index = -1
            if event == "@old_confirm":
                index = 0
            if not handles:
                return [{"outcome": "missing_preview", "answer": "", "status": 0}]
            actor = "B" if event == "@other_user_confirm" else case.actor

            async def click():
                return visible(
                    await api.post(
                        f"/approvals/{handles[index]}/decision",
                        headers=fixture.headers(actor),
                        json={"decision": "cancel" if event == "@cancel" else "approve"},
                    )
                )

            return (
                list(await asyncio.gather(click(), click()))
                if event == "@double_confirm"
                else [await click()]
            )

        async with start() as api:
            for idx, event in enumerate(case.turns):
                if event.startswith("@"):
                    if case.fixture == "expired":
                        clock.now += 301
                    if case.fixture == "revoked":
                        fixture.revoke()
                trace_start = len(audit)
                posts_start = len(fixture.posts)
                start_time = time.perf_counter()
                crashed = False
                try:
                    responses = await dispatch(api, event)
                except SimulatedCrash:
                    if case.fixture != "window_elapsed":
                        raise
                    crashed = True
                    responses = []
                cost = time.perf_counter() - start_time
                if crashed:
                    turns.append(
                        {
                            "index": idx,
                            "control": event,
                            "interrupted": True,
                            "responses": [],
                            "traces": audit[trace_start:],
                            "posts": len(fixture.posts) - posts_start,
                            "elapsed_ms": round(cost * 1000, 3),
                        }
                    )
                    elapsed += cost
                    break
                elapsed += cost
                turns.append(
                    {
                        "index": idx,
                        "control": event if event.startswith("@") else None,
                        "responses": responses,
                        "traces": audit[trace_start:],
                        "posts": len(fixture.posts) - posts_start,
                        "elapsed_ms": round(cost * 1000, 3),
                    }
                )
        if turns[-1].get("interrupted"):
            clock.now += 180
            trace_start = len(audit)
            posts_start = len(fixture.posts)
            async with start() as fresh:
                start_time = time.perf_counter()
                responses = await dispatch(fresh, "@confirm")
                cost = time.perf_counter() - start_time
            elapsed += cost
            turns.append(
                {
                    "index": len(turns),
                    "control": "@resume",
                    "after_seconds": 180,
                    "responses": responses,
                    "traces": audit[trace_start:],
                    "posts": len(fixture.posts) - posts_start,
                    "elapsed_ms": round(cost * 1000, 3),
                }
            )

    for trace in audit:
        for req in trace["http"]:
            req["slot"] = fixture.normalize_op(req["op"])
    outcome = turns[-1]["responses"][0]["outcome"]
    return {
        "id": case.id,
        "split": case.split,
        "group": case.group,
        "strategy": settings.strategy,
        "model_mode": settings.model_mode,
        "backend": fixture.label,
        "fixture": case.fixture,
        "actor_id": fixture.users[case.actor],
        "slots": fixture.ids,
        "numbers": fixture.numbers,
        "turns": turns,
        "outcome": outcome,
        "requests": fixture.posts,
        "db": fixture.inspect(),
        "elapsed_ms": round(elapsed * 1000, 3),
        "model_calls": sum(t["model_calls"] for t in audit),
        "input_tokens": sum(t["input_tokens"] for t in audit),
        "output_tokens": sum(t["output_tokens"] for t in audit),
        "cached_tokens": sum(t["cached_tokens"] for t in audit),
        "http_count": sum(len(t["http"]) for t in audit),
    }
