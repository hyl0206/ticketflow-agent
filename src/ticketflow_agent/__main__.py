"""Small localhost CLI. Synthetic approval events are confined to an in-process sandbox."""

import argparse
import asyncio
import getpass
import json
import os
import re
import sys
from contextlib import asynccontextmanager

import httpx
import uvicorn

from .api import create_app, demo_app
from .config import Settings
from .sandbox import Sandbox

FIRST = "上次那个 VPN 问题又来了，别给我开重复单。"
SECOND = (
    "登录那张。E101，提示验证码过期。已经校时，换了新验证码还是失败。"
    "查下手册，如果原来那张关了，就按 HIGH 报修。"
)


def show(reply: dict):
    print("助手 ›", reply["answer"])
    if draft := reply.get("draft"):
        print(json.dumps(draft, ensure_ascii=False, indent=2))
    if citations := reply.get("citations"):
        print("引用 ›", "、".join(citations))


async def dispatch(api: httpx.AsyncClient, message: str, sid: str, handle: str | None):
    if message in ("/approve", "/cancel"):
        if not handle or not re.fullmatch(r"[A-Za-z0-9_-]{43}", handle):
            print("当前没有待确认的预览。")
            return None
        response = await api.post(f"/approvals/{handle}/decision", json={"decision": message[1:]})
    else:
        response = await api.post(f"/sessions/{sid}/messages", json={"text": message})
    result = response.json()
    show(result)
    return result


@asynccontextmanager
async def local_api(java: Sandbox):
    app = demo_app(java)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://local.test",
            headers={"Authorization": "Bearer demo-A"},
        ) as api,
    ):
        yield api


async def demo(lost_response: bool):
    java = Sandbox("lost_response" if lost_response else "default")
    print("TicketFlow Copilot · 本地模拟演示 · 离线规划器和合成 Java 服务")
    print("故障注入 ›", "首次提交成功后丢弃回执" if lost_response else "无")
    async with local_api(java) as api:
        handle = None
        for message in (FIRST, SECOND, "/approve"):
            print("模拟员工 ›", "点击确认提交" if message == "/approve" else message)
            result = await dispatch(api, message, "vpn-demo", handle)
            if result is None:
                raise RuntimeError("未生成待确认预览")
            handle = result.get("approval_id")
            if message != "/approve" and java.posts:
                raise RuntimeError("确认前意外写入")
    if len(java.outbox) != 1 or len(java.posts) != 1 + int(lost_response):
        raise RuntimeError("合成写入次数异常")
    if java.posts[0] != java.posts[-1]:
        raise RuntimeError("恢复时请求已改变")
    print(f"核对 › 创建请求 {len(java.posts)} 次，新增工单 {len(java.outbox)} 张。")


async def chat(port: int, sid: str):
    """Explicit localhost connection. Never put a Java credential into command-line arguments."""
    async with httpx.AsyncClient(
        base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=240
    ) as api:
        health = (await api.get("/health")).json()
        if health.get("backend") == "demo" and health.get("model") == "mock":
            token = "demo-A"  # noqa: S105 - public fixture name, accepted only by Sandbox.
            print("本地合成员工 A，模拟写入只在本次服务进程中存在。")
        elif health.get("backend") == "java" and sys.stdin.isatty():
            print("连接 Java，确认提交将真实创建工单。模型配置为", health["model"])
            token = getpass.getpass("请输入本次 Java Bearer 凭证（隐藏输入，不带前缀） ")
            if not re.fullmatch(r"[A-Za-z0-9._~+/=-]{1,8192}", token):
                raise SystemExit("凭证格式不正确")
        else:
            raise SystemExit("无法验证服务类型或缺少安全输入终端")
        api.headers["Authorization"] = "Bearer " + token
        print("输入问题或 /quit。预览后输入 /approve 或 /cancel，其他消息会让旧预览失效。")
        handle = None
        while True:
            try:
                message = (await asyncio.to_thread(input, "你 › ")).strip()
            except EOFError:
                break
            if message == "/quit":
                break
            if not message:
                continue
            try:
                result = await dispatch(api, message, sid, handle)
            except (httpx.HTTPError, ValueError, KeyError):
                print("未获得有效回执，请核实服务状态。不会自动重发或新建。")
                continue
            if not result:
                continue
            handle = result.get("approval_id")
            if handle:
                print("请核对全部字段。/approve 提交，/cancel 放弃。")


def main(argv: list[str] | None = None):
    root = argparse.ArgumentParser(prog="ticketflow-agent", description="TicketFlow 员工助手")
    subs = root.add_subparsers(dest="cmd", required=True)
    simulation = subs.add_parser("demo", help="纯离线演示合成 VPN 流程")
    simulation.add_argument("--lost-response", action="store_true", help="丢弃第一次创建回执")
    service = subs.add_parser("serve", help="在本机启动单进程 FastAPI")
    target = service.add_mutually_exclusive_group(required=True)
    target.add_argument("--demo", action="store_true", help="演示环境，无真实业务请求")
    target.add_argument("--java", action="store_true", help="连接显式配置的 Java 测试服务")
    terminal = subs.add_parser("chat", help="连接已启动的本地服务")
    terminal.add_argument("--sid", default="local")
    for parser in (service, terminal):
        parser.add_argument("--port", type=int, default=17860)
    args = root.parse_args(argv)
    if args.cmd == "demo":
        asyncio.run(demo(args.lost_response))
        return
    if not 1024 <= args.port <= 65535:
        root.error("请使用 1024 至 65535 的端口")
    if args.cmd == "chat":
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", args.sid):
            root.error("会话 ID 只能包含 1 至 64 个字母、数字、下划线或连字符")
        try:
            asyncio.run(chat(args.port, args.sid))
        except (httpx.HTTPError, ValueError, KeyError):
            raise SystemExit("无法连接本机 TicketFlow，请检查端口和健康接口") from None
        return
    if args.java and not os.getenv("JAVA_BASE_URL"):
        root.error("请显式指定隔离测试栈的 JAVA_BASE_URL")
    app = demo_app() if args.demo else create_app(Settings())
    uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False, workers=1)


if __name__ == "__main__":
    main()
