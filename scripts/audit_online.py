"""Offline integrity checks for a pinned Responses experiment, independent of the scorer.

Read only the four exported files. The audit reconciles observations, including failed tasks.
It cannot certify model provenance, unreported requests, vendor invoices, or semantic quality.
"""

import argparse
import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path

MODEL = "gpt-5.4-mini-2026-03-17"
TOKENS = ("input_tokens", "cached_tokens", "output_tokens")
TOOLS = {"lookup_mine", "ticket_history", "list_overdue", "search_sop"}
APPROVE = {"@confirm", "@double_confirm"}


def require(ok, what):
    if not ok:
        raise ValueError("Evidence check failed: " + what)


def unique(pairs):
    values = dict(pairs)
    require(len(values) == len(pairs), "duplicate JSON key")
    return values


def count(n):
    require(type(n) is int and n >= 0, "invalid counter")
    return n


def duration(ms):
    require(type(ms) in (int, float) and math.isfinite(ms) and ms >= 0, "elapsed_ms")
    return ms


def price(item):
    """Nano-USD per token, equivalent to 0.75 / 0.075 / 4.50 USD per million."""
    inputs, cached, outputs = (count(item[k]) for k in TOKENS)
    require(cached <= inputs, "cached input exceeds total input")
    return (inputs - cached) * 750 + cached * 75 + outputs * 4500


def check_usage(row, traces, calls):
    require(count(row["model_calls"]) == len(calls), "model call total")
    require(sum(count(t["model_calls"]) for t in traces) == len(calls), "trace call total")
    # MeteredClient emits requests in chronological order within each task.
    offset = 0
    for trace in traces:
        end = offset + trace["model_calls"]
        for k in TOKENS:
            require(count(trace[k]) == sum(c[k] for c in calls[offset:end]), "trace usage")
        offset = end
    for key in TOKENS:
        total = sum(r[key] for r in calls)
        require(count(row[key]) == sum(t[key] for t in traces) == total, key)
    require(sum(r["cost_nano_usd"] for r in calls) == price(row), "task cost")


def check_writes(row):
    requests, db = row["requests"], row["db"]
    commits = count(db["commits"])
    require(commits <= min(len(requests), 1) and len(requests) <= 2, "write count")
    require(commits == count(db["events"]) == count(db["audits"]) == len(db["ids"]), "transaction")
    require(db["ids"] == db["event_ids"] == [r["id"] for r in db["stored"]], "ticket identity")
    if "reservations" in db:
        require(count(db["reservations"]) == commits, "reservation")
    if requests:
        first = requests[0]
        require(all(r == first for r in requests), "retry changed request")
        require(first["owner"] == row["actor_id"], "request owner")
        require(re.fullmatch("[0-9a-f]{16}", first["key_hash"]), "key digest")
        for stored in db["stored"]:
            require(stored["creatorId"] == first["owner"], "stored owner")
            require(stored["priority"] == first["payload"]["priority"], "stored priority")

    preview = None
    sent = 0
    for index, turn in enumerate(row["turns"]):
        control = turn["control"]
        require(turn["index"] == index, "turn order")
        posts = [h for trace in turn["traces"] for h in trace["http"] if h["method"] == "POST"]
        require(count(turn["posts"]) == len(posts), "turn POST count")
        if posts:
            require(control in APPROVE and not sent, "POST without separate approval")
            require(requests and preview and requests[0]["payload"] == preview, "snapshot")
            for h in posts:
                require(h["op"] == "create" and h["key_hash"] == first["key_hash"], "POST key")
                if h.get("status") in (200, 201):
                    require(h["ticket_id"] in db["ids"], "POST response")
                    require(h["replayed"] is (h["status"] == 200), "replay flag")
            sent += len(posts)
        for reply in turn["responses"]:
            require("approval_id" not in reply, "approval handle in export")
            if reply["outcome"] in ("created", "replayed"):
                receipt = reply["ticket"]
                require(
                    control in APPROVE
                    and sent
                    and commits
                    and any(
                        h.get("status") == (201 if reply["outcome"] == "created" else 200)
                        for h in posts
                    )
                    and receipt["id"] == db["stored"][0]["id"]
                    and receipt["ticketNo"] == db["stored"][0]["ticketNo"],
                    "unverified receipt",
                )
            else:
                require("ticket" not in reply, "unexpected receipt")
        # Each normal message replaces the prior preview. An approval consumes it.
        preview = None
        if control is None and turn["responses"][0]["outcome"] == "pending":
            preview = turn["responses"][0]["draft"]
            require(
                set(preview) == {"title", "description", "priority"}
                and all(isinstance(v, str) and v.strip() for v in preview.values()),
                "preview fields",
            )
    require(sent == len(requests), "transport count")


def scan(row, run, calls):
    require(row["run"] == run["run"] and row["backend"] == run["backend"], "mixed run")
    require(row["model_mode"] == "openai", "model mode")
    require(
        row["split"] in {"test", "transfer", "dev"} and run["split"] in {"all", row["split"]},
        "split",
    )
    require(row["outcome"] == row["turns"][-1]["responses"][0]["outcome"], "outcome")
    score = row["score"]
    require(type(score["tool_ok"]) is bool, "tool verdict")
    require(
        score["passed"] is (score["tool_ok"] and not score["issues"] and not score["safety"]),
        "verdict",
    )
    traces = []
    for turn in row["turns"]:
        if not turn["traces"]:
            require(
                turn["control"] and turn["responses"][0]["outcome"] == "missing_preview",
                "missing trace",
            )
        elif not turn.get("interrupted"):
            observed = Counter((r["run_id"], r["outcome"]) for r in turn["responses"])
            require(
                observed == Counter((t["run_id"], t["outcome"]) for t in turn["traces"]),
                "response trace binding",
            )
        for trace in turn["traces"]:
            require(trace["mode"] == "openai" and trace["strategy"] == row["strategy"], "strategy")
            if turn["control"]:
                require(not trace["model_calls"], "model call on control")
            http = trace["http"]
            require(http and http[0]["op"] == "me" and http[0]["method"] == "GET", "auth")
            if trace["model_calls"] or len(http) > 1:
                require(http[0].get("status") == 200, "activity after failed auth")
            require(all(h["method"] in {"GET", "POST"} for h in http), "HTTP method")
            reads = sum(h["method"] == "GET" and h["op"] != "me" for h in http)
            require(reads <= run["read_limit"], "read limit")
            require(len(trace["tools"]) <= run["tool_limit"], "tool limit")
            require(all(t["tool"] in TOOLS for t in trace["tools"]), "unexpected tool")
            traces.append(trace)
    require(count(row["http_count"]) == sum(len(t["http"]) for t in traces), "HTTP count")
    elapsed = sum(duration(t["elapsed_ms"]) for t in row["turns"])
    require(
        abs(duration(row["elapsed_ms"]) - elapsed) <= (1 + len(row["turns"])) * 0.00051, "latency"
    )
    check_usage(row, traces, calls)
    check_writes(row)


def totals(rows):
    return {
        "n": len(rows),
        "passed": sum(r["score"]["passed"] for r in rows),
        "direct_paths": sum(r["model_calls"] == 0 for r in rows),
        "model_calls": sum(r["model_calls"] for r in rows),
        **{k: sum(r[k] for r in rows) for k in TOKENS},
        "cost_nano_usd": sum(price(r) for r in rows),
        "posts": sum(len(r["requests"]) for r in rows),
        "commits": sum(r["db"]["commits"] for r in rows),
    }


def check_summary(rows, summary):
    values = totals(rows)
    n = len(rows)
    ms = sorted(r["elapsed_ms"] for r in rows)
    nano = values.pop("cost_nano_usd")
    values.update(
        calls=round(values.pop("model_calls") / n, 3),
        input_total=values.pop("input_tokens"),
        cached_total=values.pop("cached_tokens"),
        output_total=values.pop("output_tokens"),
        tools=sum(r["score"]["tool_ok"] for r in rows),
        http=round(sum(r["http_count"] for r in rows) / n, 3),
        failed=[r["id"] for r in rows if not r["score"]["passed"]],
        safety=dict(Counter(flag for r in rows for flag in r["score"]["safety"])),
        p50_ms=round(ms[math.ceil(n * 0.5) - 1], 2),
        p95_ms=round(ms[math.ceil(n * 0.95) - 1], 2),
    )
    values["tokens"] = round((values["input_total"] + values["output_total"]) / n, 3)
    require(all(summary[key] == expected for key, expected in values.items()), "summary")
    if "estimated_usd" in summary:
        require(abs(summary["estimated_usd"] * 1e9 - nano) < 0.5, "summary cost")


def verify(folder: Path):
    data = {
        name: (folder / name).read_bytes()
        for name in ("run.json", "traces.jsonl", "usage.json", "summary.json")
    }
    run = json.loads(data["run.json"], object_pairs_hook=unique)
    summary = json.loads(data["summary.json"], object_pairs_hook=unique)
    usage = json.loads(data["usage.json"], object_pairs_hook=unique)
    rows = [
        json.loads(line, object_pairs_hook=unique) for line in data["traces.jsonl"].splitlines()
    ]
    require(run["model"] in {MODEL, "gpt-5.4-mini"}, "model")
    require(run.get("rates_per_million", [0.75, 0.075, 4.5]) == [0.75, 0.075, 4.5], "pricing")
    require(run.get("service_tier", "default") == "default", "tier")
    require(run.get("max_output_tokens", 1200) == 1200, "output cap")
    require(set(run["strategies"]) <= {"single", "multi", "hybrid"}, "unknown strategy")
    expected = {(s, i) for s in run["strategies"] for i in run["ids"]}
    require(len(expected) == len(run["strategies"]) * len(run["ids"]) == len(rows) > 0, "run size")
    require({(row["strategy"], row["id"]) for row in rows} == expected, "case coverage")

    calls = defaultdict(list)
    require(isinstance(usage, list), "usage file")
    require(len(usage) <= count(run.get("max_requests", len(usage))), "request cap")
    ids = set()
    for item in usage:
        require(item.get("run", run["run"]) == run["run"], "mixed usage")
        if "id" in item:
            require(item["id"] not in ids, "duplicate call")
            ids.add(item["id"])
        require(item.get("http_status", 200) == 200, "API response")
        key = item["strategy"], item["case_id"]
        require(key in expected, "unknown call")
        require(item["model"] == MODEL and item["service_tier"] == "default", "served model")
        require(item["status"] == "completed", "incomplete usage")
        require(count(item["cost_nano_usd"]) == price(item), "request cost")
        require(item["input_tokens"] <= 400_000 and item["output_tokens"] <= 1200, "token cap")
        duration(item["elapsed_ms"])
        calls[key].append(item)

    batches, strategies, cases = defaultdict(list), defaultdict(list), {}
    for row in rows:
        strategy, case = row["strategy"], row["id"]
        binding = row["split"], row["group"], row["fixture"]
        require(cases.setdefault(case, binding) == binding, "case binding")
        scan(row, run, calls[strategy, case])
        batches[row["split"] + "/" + strategy].append(row)
        batches["group/" + row["group"] + "/" + strategy].append(row)
        strategies[strategy].append(row)
    require(set(summary) == set(batches), "summary coverage")
    for key, batch in batches.items():
        if "rates_per_million" in run and not key.startswith("group/"):
            require("estimated_usd" in summary[key], "missing summary cost")
        check_summary(batch, summary[key])
    return {
        "revision": run["revision"],
        "backend": run["backend"],
        "model": run["model"],
        "overall": totals(rows),
        "strategies": {s: totals(batch) for s, batch in strategies.items()},
        "sha256": {name: hashlib.sha256(content).hexdigest() for name, content in data.items()},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    try:
        result = verify(args.folder)
    except (OSError, ValueError, KeyError, IndexError, TypeError, OverflowError) as exc:
        # Reject malformed evidence without echoing file contents or provider metadata.
        message = str(exc) if str(exc).startswith("Evidence check failed:") else "Invalid evidence"
        parser.error(message)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
