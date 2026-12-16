"""Small two-hop read experiment for the private D20 lab, including cross-user follow-ups."""

import argparse
import asyncio
import json
import math
import re
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from ticketflow_agent.config import Settings

from .check_tcp import local_server
from .lab import D20, Lab, check

# A and B deliberately use the same session names. A alternates two different tickets.
SLOTS = (("A", 103, "处理中"), ("B", 201, "已解决"), ("A", 104, "已分配"), ("B", 201, "已解决"))
ORDER = (1, 4, 4, 1)


def summarize(blocks, width):
    chosen = [b for b in blocks if b["in_flight"] == width]
    rows = [row for b in chosen for row in b["observations"]]
    wall = sum(block["wall_ms"] for block in chosen)
    times = sorted(o["total_ms"] for o in rows)
    return {
        "messages": len(rows),
        "followups": sum(r["turn"] == 2 for r in rows),
        "owner_and_status_matches": sum(r["matched"] for r in rows),
        "java_get": sum(len(o["get"]) for o in rows),
        "java_post": sum(r["posts"] for r in rows),
        "p50_ms": times[math.ceil(len(times) * 0.50) - 1],
        "p95_ms": times[math.ceil(len(times) * 0.95) - 1],
        "wall_ms": round(wall, 3),
        "observed_messages_s": round(1000 * len(rows) / wall, 2),
    }


async def block(api, lab, traces, tag, width, rounds):
    async def send(group, slot, turn):
        actor, alias, label = SLOTS[slot]
        sid = f"read-{tag}-{group}-{slot // 2}"
        ticket = lab.id(alias)
        text = f"看看工单 #{ticket} 的进度" if turn == 1 else "它现在什么状态？"
        started = time.perf_counter()
        response = await api.post(
            f"/sessions/{sid}/messages",
            headers=lab.accounts[actor].headers(),
            json={"text": text},
        )
        elapsed = (time.perf_counter() - started) * 1000
        check(response.status_code == 200, f"Read failed at {tag}/{slot}: {response.status_code}")
        result = response.json()
        check(result["outcome"] == "status", "Read did not reach a status")
        seen = re.findall(r"#(\d+)", result["answer"])
        matches = seen == [str(ticket)] and label in result["answer"]
        check(matches, "Status or user/session binding mismatch")
        return {
            "run_id": result["run_id"],
            "actor": actor,
            "session_slot": f"{group}-{slot // 2}",
            "expected_ticket": ticket,
            "observed_ticket": int(seen[0]),
            "status": label,
            "turn": turn,
            "matched": matches,
            "total_ms": round(elapsed, 3),
        }

    rows = []
    start = len(traces)
    before = time.perf_counter()
    for group in range(rounds):
        for turn, order in ((1, [0, 1, 2, 3]), (2, [3, 2, 1, 0])):
            for pos in range(0, 4, width):
                tasks = [send(group, slot, turn) for slot in order[pos : pos + width]]
                rows.extend(await asyncio.gather(*tasks))
    duration = (time.perf_counter() - before) * 1000
    by_id = {t["run_id"]: t for t in traces[start:]}
    check(len(by_id) == len(rows) == len(traces) - start, "Incomplete audit")
    for row in rows:
        trace = by_id[row["run_id"]]
        events = trace["http"]
        check(
            [r["op"] for r in events] == ["me", f"detail:{row['expected_ticket']}"],
            "Unexpected Java request sequence",
        )
        check(
            all(r["method"] == "GET" and r["status"] == 200 and r.get("trace_id") for r in events),
            "Non-read request or missing trace",
        )
        check(trace["mode"] == "mock" and trace["input_tokens"] == 0, "Unexpected model")
        row.update(
            get=[e["trace_id"] for e in events],
            posts=sum(e["method"] == "POST" for e in events),
            local_decisions=trace["model_calls"],
        )
    return {"in_flight": width, "wall_ms": round(duration, 3), "observations": rows}


async def run(lab: Lab, root: Path):
    settings = Settings(
        java_base_url=lab.url,
        data_dir=root,
        model_mode="mock",
        strategy="multi",
        search_method="bm25",
        vector_path=None,
        audit_enabled=True,
        allow_paid_api=False,
        openai_max_requests=0,
    )
    traces = []
    async with local_server(settings, traces) as api:
        warmup = await block(api, lab, traces, "warm", 4, 1)
        trials = []
        for n, width in enumerate(ORDER):
            trials.append(await block(api, lab, traces, str(n), width, 3))
    check(len({r["trace_id"] for t in traces for r in t["http"]}) == len(traces) * 2, "Trace reuse")
    return {
        "utc": datetime.now(UTC).isoformat(),
        "java": D20,
        "model": "mock",
        "transport": "HTTPX -> Uvicorn (one event loop) -> Spring D20 TCP, no fault injection",
        "operation": "status by id then follow-up by pronoun, two actors share session names",
        "warmup_excluded": len(warmup["observations"]),
        "sequence": list(ORDER),
        "stats": {str(w): summarize(trials, w) for w in sorted(set(ORDER))},
        "blocks": trials,
    }


def check_state(lab, root):
    check(
        not any(
            account.token.encode() in path.read_bytes()
            for path in root.iterdir()
            if path.is_file()
            for account in lab.accounts.values()
        ),
        "Credential persisted",
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for flag in ("java", "private", "out"):
        p.add_argument("--" + flag, type=Path, required=True)
    args = p.parse_args()
    if args.out.exists():
        raise SystemExit("Choose a fresh output file")
    lab = Lab(args.java, args.private)
    try:
        lab.seed()
        with tempfile.TemporaryDirectory(prefix="tf-reads-") as tmp:
            observations = asyncio.run(run(lab, Path(tmp)))
            check_state(lab, Path(tmp))
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("x", encoding="utf8") as stream:
            json.dump(observations, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
        print(json.dumps(observations["stats"], indent=2))
    finally:
        lab.close()


if __name__ == "__main__":
    main()
