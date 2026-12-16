import os
from contextlib import asynccontextmanager

import httpx
import pytest
from asgi_lifespan import LifespanManager

from ticketflow_agent.api import create_app
from ticketflow_agent.config import Settings
from ticketflow_agent.sandbox import Sandbox


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    for env in list(os.environ):
        if env.startswith(("OPENAI_", "LANGSMITH_", "LANGCHAIN_")):
            monkeypatch.delenv(env)
    monkeypatch.setenv("MODEL_MODE", "mock")


def auth(alias="A"):
    return {"Authorization": "Bearer demo-" + alias}


@pytest.fixture
def java():
    return Sandbox()


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path)


@asynccontextmanager
async def serve(java, settings, **kwargs):
    app = create_app(settings, transport=java.transport, **kwargs)
    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://agent.test", headers=auth()
        ) as client,
    ):
        yield client


@pytest.fixture
async def api(java, settings):
    async with serve(java, settings) as client:
        yield client
