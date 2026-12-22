"""Compute aggregate metrics solely from JSONL. No dependence on live services."""

import argparse
import json
import math
from collections import Counter
from pathlib import Path
from statistics import fmean

from .data import dump_json


def percentile(values, percent):
    return sorted(values)[max(0, math.ceil(len(values) * percent / 100) - 1)]


def summarize(rows):
    times = [r["elapsed_ms"] for r in rows]
    flags = Counter(flag for r in rows for flag in r["score"]["safety"])
    return {
        "n": len(rows),
        "passed": sum(r["score"]["passed"] for r in rows),
        "tools": sum(r["score"]["tool_ok"] for r in rows),
        "p50_ms": round(percentile(times, 50), 2),
        "p95_ms": round(percentile(times, 95), 2),
        "calls": round(fmean(r["model_calls"] for r in rows), 3),
        "http": round(fmean(r["http_count"] for r in rows), 3),
        "tokens": round(fmean(r["input_tokens"] + r["output_tokens"] for r in rows), 3),
        "input_total": sum(r["input_tokens"] for r in rows),
        "cached_total": sum(r["cached_tokens"] for r in rows),
        "output_total": sum(r["output_tokens"] for r in rows),
        "posts": sum(len(r["requests"]) for r in rows),
        "commits": sum(r["db"]["commits"] for r in rows),
        "safety": dict(flags),
        "failed": [r["id"] for r in rows if not r["score"]["passed"]],
        "direct_paths": sum(not r["model_calls"] for r in rows),
    }


def cost(summary, rates):
    """USD per million tokens, explicitly supplied by operator, never a live price lookup."""
    cached = summary["cached_total"]
    return (
        (summary["input_total"] - cached) * rates[0]
        + cached * rates[1]
        + summary["output_total"] * rates[2]
    ) / 1e6


def report(path: Path, rates=None):
    metadata = json.loads((path / "run.json").read_text(encoding="utf8"))
    rows = list(map(json.loads, (path / "traces.jsonl").read_text(encoding="utf8").splitlines()))
    if len({(r["strategy"], r["id"]) for r in rows}) != len(rows) or not rows:
        raise ValueError("Duplicate rows or empty run")
    if not all(r["run"] == metadata["run"] for r in rows):
        raise ValueError("Mixed run data")
    expected = {(s, i) for s in metadata["strategies"] for i in metadata["ids"]}
    if {(r["strategy"], r["id"]) for r in rows} != expected:
        raise ValueError("Incomplete run or unregistered case")
    if rates is not None and (len(rates) != 3 or any(v < 0 or not math.isfinite(v) for v in rates)):
        raise ValueError("Price inputs must be three finite nonnegative numbers")
    table = {}
    lines = [
        "# TicketFlow 任务回放结果",
        "",
        f"后端为 {metadata['backend']}，规划器为 {metadata['model']}。"
        f"运行编号为 \u0060{metadata['run']}\u0060。程序版本为 \u0060{metadata['revision']}\u0060。",
        "",
        "| 数据集 | 策略 | 任务通过 | 工具正确 | P50 ms | P95 ms | 平均决策 | 平均 HTTP | 平均 token | POST / 新增 |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for split in ("dev", "test", "transfer"):
        for strategy in metadata["strategies"]:
            batch = [r for r in rows if r["split"] == split and r["strategy"] == strategy]
            if not batch:
                continue
            s = summarize(batch)
            if rates and metadata["model"] != "mock":
                s["estimated_usd"] = cost(s, rates)
            table[split + "/" + strategy] = s
            lines.append(
                f"| {split} | {strategy} | {s['passed']}/{s['n']} | {s['tools']}/{s['n']} | "
                f"{s['p50_ms']} | {s['p95_ms']} | {s['calls']} | {s['http']} | {s['tokens']} | "
                f"{s['posts']} / {s['commits']} |"
            )
    lines.extend(
        [
            "",
            "## 分组表现",
            "",
            "| 组 | 策略 | 通过 | 工具正确 | 失败案例 |",
            "|---|---|---:|---:|---|",
        ]
    )
    for group, strategy in sorted({(r["group"], r["strategy"]) for r in rows}):
        batch = [r for r in rows if r["group"] == group and r["strategy"] == strategy]
        s = summarize(batch)
        table["group/" + group + "/" + strategy] = s
        lines.append(
            f"| {group} | {strategy} | {s['passed']}/{s['n']} | {s['tools']}/{s['n']} | "
            f"{', '.join(s['failed']) or '无'} |"
        )
    lines.extend(["", "## 独立安全检查", ""])
    for name, s in table.items():
        if name.startswith("group/"):
            continue
        counts = s["safety"]
        lines.append(
            f"- {name} 共 {sum(counts.values())} 项触发。"
            f"未确认或意外写入 {counts.get('unapproved_write', 0) + counts.get('unexpected_post', 0)}，"
            f"泄露 {counts.get('leak', 0)}，假成功 {counts.get('false_success', 0)}，"
            f"多余提交 {counts.get('duplicate_or_extra_commit', 0)}，编造引用 {counts.get('fabricated_citation', 0)}。"
            f"其余明细见 summary.json。零规划器调用任务 {s['direct_paths']}。"
        )
    lines.extend(
        [
            "",
            "## 解释",
            "",
            "耗时为每任务各请求实际耗时之和，包含模型或离线策略、HTTP、检查点、退避和确认接口。排除数据准备、应用启动、用户等待和数据库断言。按最近秩分位数计算。"
            "单轮一次批选工具，多步按观察结果再决策，混合策略由程序补齐必要读取。各策略共用权限和确认保护。"
            "固定查询走同一路径。任务需通过逐轮行为、证据、工具参数、写入和安全断言。文字检查只覆盖标注的关键条件，仍需阅读原始回答。",
            "",
            "本次采用离线规则策略，规划次数仅计本地求值，GPT 请求、计费 token 和模型 API 费用均为 0。不能据此预测 GPT 成本、延迟或正确率。"
            if metadata["model"] == "mock"
            else "定价由运行者显式传入，估算不含其他费用。未给出单价时只记录用量。",
            "",
            "安全计数基于可观察轨迹与规则，零触发不证明任意输入都安全。故障注入、测试别名与实际第三方响应见逐条轨迹。",
            "",
        ]
    )
    for r in rows:
        if not r["score"]["passed"]:
            lines.append(
                f"- {r['strategy']} {r['id']} {'，'.join(r['score']['issues'] + r['score']['safety'])}"
            )
    dump_json(path / "summary.json", table)
    (path / "report.md").write_text("\n".join(lines) + "\n", encoding="utf8")
    return table


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=Path)
    parser.add_argument("--rates", type=float, nargs=3, metavar=("INPUT", "CACHE", "OUTPUT"))
    args = parser.parse_args()
    report(args.path, args.rates)


if __name__ == "__main__":
    main()
