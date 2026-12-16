"""FastAPI entry points. The authentication header is read only once per request."""

from contextlib import asynccontextmanager
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .client import Failure, TicketFlow
from .config import Settings
from .contracts import History, Lookup, Overdue
from .telemetry import Trace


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
    return JSONResponse(
        {"outcome": error.outcome, "answer": error.explain(), "run_id": trace.run_id},
        status_code=status,
        headers=headers,
    )


def create_app(
    settings: Settings | None = None, *, transport: httpx.AsyncBaseTransport | None = None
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
            yield

    app = FastAPI(
        title="TicketFlow Copilot",
        lifespan=lifespan,
        swagger_ui_parameters={"persistAuthorization": False},
    )

    @app.exception_handler(RequestValidationError)
    async def invalid(_, exc):
        return JSONResponse(
            {"outcome": "invalid", "answer": "请检查请求字段和类型。"}, status_code=422
        )

    @app.get("/health")
    async def health():
        return {"status": "up", "model": settings.model_mode}

    bearer = HTTPBearer(auto_error=False)
    Auth = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]

    @app.post("/queries")
    async def query(tool: Lookup | History | Overdue, request: Request, auth: Auth):
        trace = Trace()
        try:
            if not auth or len(request.headers.getlist("authorization")) != 1:
                raise Failure("reauth")
            client = TicketFlow(app.state.http, auth.credentials, settings, trace)
            await client.authenticate()
            data = await client.read(tool)
            return {"data": data, "run_id": trace.run_id}
        except Failure as exc:
            return problem(exc, trace)

    return app
