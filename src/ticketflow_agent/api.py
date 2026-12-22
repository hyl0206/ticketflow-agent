"""FastAPI entry points. The authentication header is read only once per request."""

import time
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path as Directory
from tempfile import TemporaryDirectory
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, Path, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AliasChoices, Field, field_validator

from .client import Failure, TicketFlow
from .config import Settings
from .contracts import DecisionBody, History, Lookup, Overdue, Strict
from .http_policy import StrictRoute
from .telemetry import Trace
from .workflow import engine


class Message(Strict):
    text: str = Field(
        min_length=1, max_length=2000, validation_alias=AliasChoices("text", "message")
    )

    @field_validator("text")
    @classmethod
    def nonblank(cls, v):
        if not v.strip():
            raise ValueError("消息为空")
        return v


def problem(error: Failure, trace: Trace) -> JSONResponse:
    status = {
        "reauth": 401,
        "denied": 403,
        "scope_limited": 403,
        "invalid": 422,
        "budget": 429,
        "rate_limited": 429,
        "conflict": 409,
    }.get(error.outcome, 503)
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else {}
    if error.retry_after:
        headers["Retry-After"] = str(error.retry_after)
    headers["Cache-Control"] = "no-store"
    return JSONResponse(
        {"outcome": error.outcome, "answer": error.explain(), "run_id": trace.run_id},
        status_code=status,
        headers=headers,
    )


def create_app(
    settings: Settings | None = None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    planner=None,
    observer=None,
    clock=time.time,
    ephemeral_demo: bool = False,
):
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app):
        async with httpx.AsyncClient(
            base_url=settings.java_base_url,
            timeout=settings.http_timeout,
            transport=transport,
            trust_env=False,
        ) as http:
            app.state.http = http
            async with AsyncExitStack() as stack:
                config = settings
                if ephemeral_demo:
                    root = stack.enter_context(TemporaryDirectory(prefix="tf-demo-"))
                    config = settings.model_copy(update={"data_dir": Directory(root)})
                app.state.engine = await stack.enter_async_context(
                    engine(config, planner, observer, clock)
                )
                yield

    app = FastAPI(
        title="TicketFlow Copilot",
        lifespan=lifespan,
        swagger_ui_parameters={"persistAuthorization": False},
    )

    app.router.route_class = StrictRoute

    @app.exception_handler(RequestValidationError)
    async def invalid(_, exc):
        return JSONResponse(
            {"outcome": "invalid", "answer": "请检查请求字段和类型。"}, status_code=422
        )

    @app.get("/health")
    async def health():
        return {
            "status": "up",
            "model": settings.model_mode,
            "backend": "demo" if ephemeral_demo else "java",
        }

    bearer = HTTPBearer(auto_error=False)
    Auth = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]

    async def authenticated(request: Request, auth: Auth):
        trace = Trace()
        if not auth or len(request.headers.getlist("authorization")) != 1:
            raise Failure("reauth")
        client = TicketFlow(app.state.http, auth.credentials, settings, trace)
        request.state.client = client
        await client.authenticate()
        return client

    @app.exception_handler(Failure)
    async def failed(request: Request, exc: Failure):
        client = getattr(request.state, "client", None)
        if client:
            app.state.engine.audit(client, exc.outcome)
        return problem(exc, client.trace if client else Trace())

    @app.post("/queries")
    async def query(tool: Lookup | History | Overdue, request: Request, auth: Auth):
        client = await authenticated(request, auth)
        data = await client.read(tool)
        app.state.engine.audit(client, "ok")
        return {"data": data, "run_id": client.trace.run_id}

    @app.post("/sessions/{sid}/messages")
    async def message(
        sid: Annotated[str, Path(pattern=r"^[a-zA-Z0-9_-]{1,64}$")],
        body: Message,
        request: Request,
        auth: Auth,
    ):
        client = await authenticated(request, auth)
        result = await app.state.engine.message(client, sid, body.text)
        app.state.engine.audit(client, result.outcome)
        return {**result.model_dump(exclude_none=True), "run_id": client.trace.run_id}

    @app.post("/approvals/{opaque_id}/decision")
    async def decision(
        opaque_id: Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{43}$")],
        body: DecisionBody,
        request: Request,
        auth: Auth,
    ):
        client = await authenticated(request, auth)
        try:
            result = await app.state.engine.decision(client, opaque_id, body.decision)
        except Failure:
            raise
        except Exception:
            app.state.engine.audit(client, "interrupted")
            raise
        app.state.engine.audit(client, result.outcome)
        return {**result.model_dump(exclude_none=True), "run_id": client.trace.run_id}

    return app


def demo_app(java=None):
    """Explicit, in-memory Java double. Never enable on a shared endpoint."""
    from .sandbox import Sandbox

    return create_app(
        Settings(
            model_mode="mock",
            strategy="hybrid",
            audit_enabled=False,
            allow_paid_api=False,
            search_method="bm25",
            vector_path=None,
            tool_limit=4,
            read_limit=8,
        ),
        transport=(java or Sandbox()).transport,
        ephemeral_demo=True,
    )
