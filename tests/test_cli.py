"""Validate user-visible entry points and hermetic demo execution."""

from unittest.mock import Mock

import httpx
import pytest

from ticketflow_agent import __main__ as cli
from ticketflow_agent.api import demo_app
from ticketflow_agent.sandbox import Sandbox

from .test_m4 import CREATE


@pytest.mark.parametrize("lost", [False, True])
async def test_demo_ignores_paid_environment(monkeypatch, capsys, tmp_path, lost):
    monkeypatch.setenv("MODEL_MODE", "openai")
    monkeypatch.setenv("ALLOW_PAID_API", "true")
    monkeypatch.setenv("OPENAI_MAX_REQUESTS", "10")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    await cli.demo(lost)
    text = capsys.readouterr().out
    assert f"创建请求 {1 + int(lost)} 次，新增工单 1 张" in text
    assert "KB-01" in text and "#102" in text and "HIGH" in text
    assert "approval_id" not in text and "demo-A" not in text
    assert not list(tmp_path.iterdir())


async def test_demo_discards_state_and_supports_manual_decision(capsys):
    app = demo_app()
    async with app.router.lifespan_context(app):
        data_dir = app.state.engine.settings.data_dir
        assert (data_dir / "actions.sqlite").exists()
        async with httpx.AsyncClient(
            base_url="http://local",
            transport=httpx.ASGITransport(app=app),
            headers={"Authorization": "Bearer demo-A"},
        ) as api:
            assert (await api.get("/health")).json() == {
                "status": "up",
                "model": "mock",
                "backend": "demo",
            }
            assert await cli.dispatch(api, "/approve", "flow", None) is None
            preview = await cli.dispatch(api, CREATE, "flow", None)
            assert preview is not None
            receipt = await cli.dispatch(api, "/cancel", "flow", preview["approval_id"])
            assert receipt["outcome"] == "cancelled"
            assert preview["approval_id"] not in capsys.readouterr().out
    assert not data_dir.exists()


@pytest.mark.parametrize(
    "argv",
    [
        ["serve"],
        ["serve", "--java"],
        ["serve", "--demo", "--java"],
        ["serve", "--demo", "--port", "80"],
        ["chat", "--sid", "/"],
    ],
)
def test_invalid_launch_is_closed(monkeypatch, argv):
    monkeypatch.delenv("JAVA_BASE_URL", raising=False)
    with pytest.raises(SystemExit):
        cli.main(argv)


def test_access_logs_are_disabled_and_bound_to_loopback(monkeypatch):
    run = Mock()
    monkeypatch.setattr(cli.uvicorn, "run", run)
    cli.main(["serve", "--demo"])
    assert run.call_args.kwargs == {
        "host": "127.0.0.1",
        "port": 17860,
        "access_log": False,
        "workers": 1,
    }


async def test_terminal_controls_and_plain_text_are_separate(monkeypatch, capsys):
    backend = Sandbox()
    async with cli.local_api(backend) as api:
        responses = iter(["/approve", CREATE, "/cancel", CREATE, "/approve", "/quit"])
        monkeypatch.setattr("builtins.input", lambda prompt: next(responses))
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: FakeContext(api))
        await cli.chat(17860, "local")
    assert len(backend.posts) == 1
    assert "创建成功" in capsys.readouterr().out


class FakeContext:
    def __init__(self, client):
        self.client = client

    async def __aenter__(self):
        return self.client

    async def __aexit__(self, *_):
        pass
