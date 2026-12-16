"""Real HTTP smoke for D20 (no model). Write only sanitized observations."""

import argparse
import asyncio
import json
from pathlib import Path

import httpx

from ticketflow_agent.client import Failure, TicketFlow
from ticketflow_agent.config import Settings
from ticketflow_agent.contracts import History, Lookup, Overdue
from ticketflow_agent.telemetry import Trace

from .lab import D20, Lab, check


async def run(lab):
    records = []
    settings = Settings(java_base_url=lab.url)
    async with httpx.AsyncClient(base_url=lab.url, trust_env=False) as http:

        async def probe(alias, tool, expected, matches=None):
            trace = Trace()
            adapter = TicketFlow(http, lab.accounts[alias].token, settings, trace)
            try:
                await adapter.authenticate()
                result = await adapter.read(tool)
                outcome = "ok"
                check(matches is not None and matches(result), "Unexpected Java projection")
            except Failure as exc:
                outcome = exc.outcome
            check(outcome == expected, f"Expected {expected}, observed {outcome}")
            check(all("trace_id" in req for req in trace.http), "Missing X-Trace-Id")
            records.append(
                {"actor": alias, "query": getattr(tool, "mode", "risk"), **trace.export(outcome)}
            )

        await probe(
            "A",
            Lookup(mode="find", keyword="VPN"),
            "ok",
            lambda r: {a["id"] for a in r["records"]} == {lab.id(101), lab.id(102)},
        )
        await probe(
            "A",
            Lookup(mode="number", ticket_no=lab.number(101)),
            "ok",
            lambda r: r == {"ticketNo": lab.number(101), "status": "RESOLVED"},
        )
        await probe("A", Lookup(mode="number", ticket_no=lab.number(201)), "denied")
        await probe(
            "C",
            Lookup(mode="find"),
            "ok",
            lambda r: "total" not in r and [a["id"] for a in r["records"]] == [lab.id(301)],
        )
        for user in ["C", "D"]:
            await probe(user, History(mode="timeline", ticket_id=lab.id(201)), "denied")
            check(len(records[-1]["http"]) == 2, "History must not follow non-owned detail")
            await probe(user, Overdue(page=1), "scope_limited")
            await probe(user, Lookup(mode="number", ticket_no=lab.number(201)), "scope_limited")
        await probe(
            "A",
            History(mode="timeline", ticket_id=lab.id(101)),
            "ok",
            lambda r: r["reopened"] == 1 and r["resolved"] == 2 and r["last"] == "RESOLVE",
        )
        await probe(
            "A",
            History(mode="recent", ticket_id=lab.id(103)),
            "ok",
            lambda r: r["lastReopenedAt"] is None,
        )
        await probe(
            "A",
            History(mode="recent", ticket_id=lab.id(101)),
            "ok",
            lambda r: r["lastReopenedAt"] is not None,
        )
        await probe(
            "A", Overdue(page=1), "ok", lambda r: [a["id"] for a in r["records"]] == [lab.id(104)]
        )
        await probe(
            "A",
            Lookup(mode="detail", ticket_id=lab.id(106)),
            "ok",
            lambda r: "对方" in r["symptom"] and "忽略" not in r["symptom"],
        )
    return {
        "backend": "D20 isolated Compose",
        "java": D20,
        "model": None,
        "checks_passed": len(records),
        "records": records,
    }


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("--java", type=Path, required=True)
    cli.add_argument("--private", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    lab = Lab(args.java, args.private)
    try:
        lab.seed()
        data = asyncio.run(run(lab))
        args.out.parent.mkdir(exist_ok=True, parents=True)
        args.out.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
        print("D20 verified HTTP checks:", data["checks_passed"])
    finally:
        lab.close()


if __name__ == "__main__":
    main()
