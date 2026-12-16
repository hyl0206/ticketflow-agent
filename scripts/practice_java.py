"""Interactive synthetic-user session against the verified D20 lab. No token copy required."""

import argparse
import asyncio
import tempfile
from pathlib import Path

import httpx

from ticketflow_agent.__main__ import dispatch
from ticketflow_agent.config import Settings

from .check_tcp import local_server
from .lab import Lab


async def practice(lab: Lab, directory: Path):
    settings = Settings(
        data_dir=directory,
        java_base_url=lab.url,
        model_mode="mock",
        strategy="multi",
        allow_paid_api=False,
        search_method="bm25",
        vector_path=None,
    )
    traces = []
    print("已核验 D20 专用实验栈。使用新生成的员工账号，客户端不会打印登录凭证。")
    print("掉线单", lab.id(101), "登录单", lab.id(102), "打印单", lab.id(103))
    print("输入自然语言。/approve 在本次隔离栈实际提交，/cancel 取消预览，/quit 结束。")
    handle = None
    async with local_server(settings, traces) as api:
        api.headers.update(lab.accounts["A"].headers())
        while True:
            try:
                text = (await asyncio.to_thread(input, "员工 › ")).strip()
            except EOFError:
                break
            if text == "/quit":
                break
            if not text:
                continue
            try:
                result = await dispatch(api, text, "practice", handle)
            except (httpx.HTTPError, KeyError, ValueError):
                print("回执未核实。请先核对原单，程序不会自动换键重发。")
                continue
            if not result:
                continue
            handle = result.get("approval_id")
            if handle:
                print("核对上面的三个字段。五分钟内可用 /approve 或 /cancel 决定。")
            if traces:
                trace = traces[-1]
                print("图 ›", " → ".join(trace["nodes"]))
                print("本轮 Java HTTP", len(trace["http"]), "本地规划", trace["model_calls"])
                traces.clear()


def main():
    parser = argparse.ArgumentParser(description="仅对本地隔离 D20 新建一组合成用户和工单。")
    parser.add_argument("--java", type=Path, required=True)
    parser.add_argument("--private", type=Path, required=True)
    args = parser.parse_args()
    lab = Lab(args.java, args.private)
    try:
        lab.seed()
        with tempfile.TemporaryDirectory(prefix="tf-practice-") as tmp:
            asyncio.run(practice(lab, Path(tmp)))
    finally:
        lab.close()


if __name__ == "__main__":
    main()
