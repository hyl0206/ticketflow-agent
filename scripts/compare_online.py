"""Generate a paired Markdown comparison from one audited two-strategy run. No API calls."""

import argparse
import json
import math
from collections import Counter
from pathlib import Path

from .audit_online import TOKENS, require, totals, verify


def rate(rows):
    return f"{sum(r['score']['passed'] for r in rows)}/{len(rows)}" if rows else "—"


def measure(rows):
    active = [r for r in rows if r["model_calls"]]
    direct = [r for r in rows if not r["model_calls"]]
    latency = sorted(r["elapsed_ms"] for r in active)
    observed = totals(rows)
    active_p95 = f"{latency[math.ceil(len(active) * 0.95) - 1]:.2f}" if active else "—"
    return (
        f"{rate(rows)} | {rate(active)} | {rate(direct)} | {observed['model_calls']} | "
        f"{active_p95} | {observed['cost_nano_usd'] / 1e9:.9f}"
    )


def describe(row):
    passed = "通过" if row["score"]["passed"] else "失败"
    return f"{passed} `{row['outcome']}`"


def path(row):
    return "、".join(row["score"]["reads"]).replace("|", "&#124;") or "—"


def comparison(folder):
    audit = verify(folder)
    rows = [json.loads(line) for line in (folder / "traces.jsonl").read_bytes().splitlines()]
    names = {"single": "单轮", "multi": "多步", "hybrid": "混合"}
    pair = [s for s in names if s in audit["strategies"]]
    require(len(pair) == 2, "need two strategies")
    left, right = (names[s] for s in pair)
    before, after = ({r["id"]: r for r in rows if r["strategy"] == s} for s in pair)
    changes = Counter(
        (a["score"]["passed"], after[i]["score"]["passed"]) for i, a in before.items()
    )
    lines = [
        "# 同题策略对照",
        "",
        f"模型 `{audit['model']}`，后端 `{audit['backend']}`。"
        "每个任务在两种策略下各执行一次。直接路径包括固定查询和提前终止。"
        "调用组只统计至少发起一次模型请求的任务，P95 为这部分任务的端到端耗时。",
        "",
        "| 策略 | 全部通过 | 调用组通过 | 直接路径通过 | API 请求 | 调用组 P95 毫秒 | 估算美元 |",
        "|---|---:|---:|---:|---:|---:|---:|",
        f"| {left} | {measure(list(before.values()))} |",
        f"| {right} | {measure(list(after.values()))} |",
        "",
        f"两组都通过 {changes[True, True]} 题，仅{left}通过 {changes[True, False]} 题，"
        f"仅{right}通过 {changes[False, True]} 题，两组都失败 {changes[False, False]} 题。",
        "",
        "## 逐题结果",
        "",
        f"请求列依次为{left}和{right}的 Responses 次数。写入列显示各组建单 POST 数与实际新增量。"
        "终态相同也可能因证据、工具、关键轮次或措辞不同而得分不同。",
        "",
        f"| 任务 | {left} | {right} | 请求 | {left}写入 | {right}写入 |",
        "|---|---|---|---:|---:|---:|",
    ]
    for i, a in before.items():
        b = after[i]
        lines.append(
            f"| {i} | {describe(a)} | {describe(b)} | {a['model_calls']} / {b['model_calls']} | "
            f"{len(a['requests'])} / {a['db']['commits']} | {len(b['requests'])} / {b['db']['commits']} |"
        )
    lines.extend(
        [
            "",
            "## 未通过的任务",
            "",
            "读取列列出每轮观测到的业务 GET 和手册查询，按轮汇总，省略身份校验。"
            "槽位数字与题库对应，详见 [逐轮证据](traces.jsonl)。",
            "",
        ]
    )
    failed = [r for r in rows if not r["score"]["passed"]]
    if not failed:
        lines.append("本批次没有失败任务。")
    else:
        lines.extend(["| 任务 | 策略 | 读取 | 检查未通过的原因 |", "|---|---|---|---|"])
    for r in failed:
        issues = [m for m in r["score"]["issues"] if not m.startswith("read evidence ")]
        if not r["score"]["tool_ok"]:
            issues.append("工具或证据不匹配")
        issues.extend(r["score"]["safety"])
        details = " · ".join(issues).replace("|", "&#124;")
        lines.append(f"| {r['id']} | {r['strategy']} | {path(r)} | {details} |")
    return "\n".join(lines) + "\n"


def aggregate(directories):
    runs = {}
    seen = set()
    counters = ("n", "passed", "model_calls", *TOKENS, "cost_nano_usd")
    counts = Counter()
    for directory in directories:
        result = verify(directory)
        run = json.loads((directory / "run.json").read_text())["run"]
        require(run not in seen and directory.name not in runs, "duplicate batch")
        seen.add(run)
        batch = {k: result["overall"][k] for k in counters}
        counts.update(batch)
        runs[directory.name] = {"run": run, **batch}
    return {"runs": runs, "total": dict(counts), "estimated_usd": counts["cost_nano_usd"] / 1e9}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", nargs="+", type=Path)
    cli.add_argument("--totals", action="store_true")
    args = cli.parse_args()
    if args.totals:
        print(json.dumps(aggregate(args.directory), indent=2))
    elif len(args.directory) == 1:
        print(comparison(args.directory[0]), end="")
    else:
        cli.error("Use --totals to sum multiple runs")


if __name__ == "__main__":
    main()
