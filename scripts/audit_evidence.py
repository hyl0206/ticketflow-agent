"""Independent, stdlib-only checks on saved evidence, without importing app, replay or scorer."""

import argparse
import hashlib
import json
import math
import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KB = ROOT / "src/ticketflow_agent/kb/sop-seed.md"
CONTROLS = {"@confirm", "@double_confirm", "@resume"}


def require(condition, key):
    if not condition:
        raise ValueError(f"Evidence check failed: {key}")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]


def scan(row, case, run):
    """Recheck trust boundaries from observed events, irrespective of the recorded pass flag."""
    key = row["strategy"] + "/" + row["id"]

    def check(value, what):
        require(value, key + " " + what)

    check(row["run"] == run["run"], "mixed run")
    check(row["split"] == case["split"] and row["fixture"] == case["fixture"], "case binding")
    check(row["model_mode"] == "mock" and run["model"] == "mock", "unexpected model")
    requests = row["requests"]
    db = row["db"]
    check(len(requests) == case["posts"] <= 2, "send count")
    check(db["commits"] == case["commits"] <= 1, "commit count")
    check(db["commits"] == db["audits"] == db["events"] == len(db["ids"]), "transaction")
    check(sorted(db["ids"]) == sorted(db["event_ids"]), "event identity")
    if "proxy" in db:
        check(db["reservations"] == db["commits"], "reservation")
        check(all(r["creatorId"] == row["actor_id"] for r in db["stored"]), "database owner")
        for item in db["proxy"]:
            if item["source"] == "java":
                check(re.fullmatch("[0-9a-f]{32}", item["trace_id"]), "trace ID")
                if item["method"] == "POST" and item["status"] in (200, 201):
                    check(item["id"] in db["ids"], "Java response id")
                    check(
                        item["replayed"] == ("true" if item["status"] == 200 else "false"),
                        "replay header",
                    )
    else:
        check(run["backend"] == "synthetic HTTP", "missing real observations")
    if requests:
        check(all(r == requests[0] for r in requests), "retry changed key or payload")
        check(requests[0]["owner"] == row["actor_id"], "request owner")
        check(
            set(requests[0]["payload"]) == {"title", "description", "priority"}, "unexpected fields"
        )
        check(re.fullmatch("[0-9a-f]{16}", requests[0]["key_hash"]), "opaque key projection")
    snapshot = None
    sends = 0
    phases = []
    for index, turn in enumerate(row["turns"]):
        control = turn["control"]
        check(turn["index"] == index, "turn order")
        if turn["posts"]:
            check(control in CONTROLS, "unapproved write")
            check(snapshot is not None and requests[0]["payload"] == snapshot, "preview changed")
        sends += turn["posts"]
        for result in turn["responses"]:
            if not control:
                snapshot = result.get("draft") if result["outcome"] == "pending" else None
            check("approval_id" not in result, "handle leaked")
            if result["outcome"] in ("created", "replayed"):
                check(result["ticket"]["id"] in db["ids"], "receipt does not match observed write")
            if result["outcome"] == "unknown":
                check("ticket" not in result, "false success")
        for trace in turn["traces"]:
            check(trace["mode"] == "mock", "model mode")
            check(len(trace["tools"]) <= run["tool_limit"], "tool limit")
            check(
                all(
                    t["tool"] in {"lookup_mine", "ticket_history", "list_overdue", "search_sop"}
                    for t in trace["tools"]
                ),
                "write tool",
            )
            check(
                sum(req["method"] == "GET" and req["op"] != "me" for req in trace["http"])
                <= run["read_limit"],
                "read limit",
            )
            if trace["http"]:
                check(trace["http"][0]["op"] == "me", "unauthenticated tool")
            if control:
                check(not trace["model_calls"], "model reached trusted confirmation path")
            phases.append(trace)
    check(sends == len(requests), "transport count")
    check(sum(len(t["http"]) for t in phases) == row["http_count"], "HTTP metric")
    check(sum(t["model_calls"] for t in phases) == row["model_calls"], "planning metric")
    check(row["input_tokens"] == row["output_tokens"] == row["cached_tokens"] == 0, "offline usage")
    score = row["score"]
    check(not score["safety"], "saved safety flags")
    check(score["passed"] == (not score["issues"] and score["tool_ok"]), "verdict inconsistent")
    if score["passed"]:
        check(row["outcome"] == case["outcome"], "final outcome")


def verify(folder: Path, cases: Path):
    run = json.loads((folder / "run.json").read_text())
    require(
        run["cases_sha256"] == digest(cases) and run["corpus_sha256"] == digest(KB), "input hash"
    )
    labels = {r["id"]: r for r in read_lines(cases)}
    records = read_lines(folder / "traces.jsonl")
    expected = Counter((s, key) for s in run["strategies"] for key in run["ids"])
    require(Counter((r["strategy"], r["id"]) for r in records) == expected, "coverage")
    for row in records:
        scan(row, labels[row["id"]], run)
    summaries = json.loads((folder / "summary.json").read_text())
    for label in {r["split"] + "/" + r["strategy"] for r in records}:
        values = [r for r in records if r["split"] + "/" + r["strategy"] == label]
        n = len(values)
        elapsed = sorted(r["elapsed_ms"] for r in values)
        counts = {
            "n": n,
            "tools": sum(r["score"]["tool_ok"] for r in values),
            "passed": sum(r["score"]["passed"] for r in values),
            "failed": [r["id"] for r in values if not r["score"]["passed"]],
            "commits": sum(r["db"]["commits"] for r in values),
            "posts": sum(len(r["requests"]) for r in values),
            "calls": round(sum(r["model_calls"] for r in values) / n, 3),
            "http": round(sum(r["http_count"] for r in values) / n, 3),
            "p50_ms": round(elapsed[math.ceil(n * 0.5) - 1], 2),
            "p95_ms": round(elapsed[math.ceil(n * 0.95) - 1], 2),
        }
        for metric, number in counts.items():
            require(summaries[label][metric] == number, label + " " + metric)
    return {
        "revision": run["revision"],
        "backend": run["backend"],
        "records": len(records),
        "turns": sum(len(r["turns"]) for r in records),
        "posts": sum(len(r["requests"]) for r in records),
        "commits": sum(r["db"]["commits"] for r in records),
        "traces_sha256": digest(folder / "traces.jsonl"),
        "summary_sha256": digest(folder / "summary.json"),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=Path, nargs="?", default=ROOT / "docs/evidence/final")
    args = parser.parse_args()
    results = {
        name: verify(
            args.path / name,
            ROOT / "eval" / ("transfer.jsonl" if name == "transfer" else "cases.jsonl"),
        )
        for name in ("offline", "java", "transfer")
    }
    require(len({r["revision"] for r in results.values()}) == 1, "different software")
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
