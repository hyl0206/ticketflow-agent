"""Execute the public synthetic benchmark against local black-box HTTP adapters."""

import argparse
import asyncio
import importlib.metadata
import json
import os
import platform
import subprocess
import uuid
from datetime import UTC, datetime
from pathlib import Path

from ticketflow_agent.config import Settings
from ticketflow_agent.planner import GPT, PROMPT_VERSION
from ticketflow_agent.retrieval import Knowledge

from .data import CASES, Fixture, dataset, dump_json, file_hash
from .meter import MODEL, RATES, Budget, MeteredClient
from .replay import replay
from .report import report
from .score import checks


def revision():
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], text=True, stderr=subprocess.DEVNULL
        ).strip()
    except (FileNotFoundError, subprocess.CalledProcessError):
        return "source archive"


async def run(args):
    settings = Settings(model_mode=args.model)
    if settings.model_mode == "openai" and not args.confirm_paid:
        raise SystemExit("Online evaluation requires explicit approval and a request cap.")
    budget = None
    if args.ledger or args.budget_usd is not None:
        if not args.ledger or args.model != "openai" or settings.openai_model != MODEL:
            raise SystemExit(f"Metered mode requires --model openai, --ledger and {MODEL}")
        budget = Budget(args.ledger, args.budget_usd)
    cases = dataset(args.cases)
    if args.split != "all":
        cases = [c for c in cases if c.split == args.split]
    if args.only:
        wanted = set(args.only.split(","))
        cases = [c for c in cases if c.id in wanted]
        if wanted != {c.id for c in cases}:
            raise SystemExit("Case IDs do not match the selected split")
    if not cases:
        raise SystemExit("No cases")
    if bool(args.java) != bool(args.private):
        raise SystemExit("--java and --private must refer to an isolated D20 lab")
    pairs = {"both": ["single", "multi"], "compare-hybrid": ["multi", "hybrid"]}
    strategies = pairs.get(args.strategy, [args.strategy])
    path = args.out
    path.mkdir(parents=True, exist_ok=True)
    output = path / "traces.jsonl"
    if output.exists() or (path / "run.json").exists():
        raise SystemExit("Choose a new evidence directory")
    backend = "D20 isolated Compose + test proxy" if args.java else Fixture.label
    kb = Knowledge()
    metadata = {
        "backend": backend,
        "revision": revision(),
        "run": uuid.uuid4().hex,
        "time": datetime.now(UTC).isoformat(),
        "model": "mock" if args.model == "mock" else settings.openai_model,
        "prompt": PROMPT_VERSION,
        "hybrid_prompt": "subject-v1" if "hybrid" in strategies else None,
        "python": platform.python_version(),
        "packages": {
            x: importlib.metadata.version(x)
            for x in (
                "langgraph",
                "langgraph-checkpoint-sqlite",
                "pydantic",
                "httpx",
                "fastapi",
                "openai",
            )
        },
        "corpus_sha256": kb.version,
        "policy_sha256": kb.policy_sha256,
        "policy_version": kb.policy_version,
        "cases_sha256": file_hash(args.cases),
        "strategies": strategies,
        "split": args.split,
        "search": settings.search_method,
        "ids": [c.id for c in cases],
        "tool_limit": settings.tool_limit,
        "read_limit": settings.read_limit,
    }
    if budget:
        metadata.update(
            rates_per_million=list(RATES),
            service_tier="default",
            max_output_tokens=1200,
            max_requests=settings.openai_max_requests,
            model_timeout=settings.model_timeout,
            turn_timeout=settings.turn_timeout,
        )
    dump_json(path / "run.json", metadata)
    planner = GPT.from_environment(settings) if args.model == "openai" else None
    meter = None
    if budget:
        # Keep the credential out of Docker and other lab subprocesses.
        os.environ.pop("OPENAI_API_KEY", None)
        meter = MeteredClient(planner.client, budget, metadata["run"])
        planner = GPT(settings, meter)
    lab = None
    try:
        if args.java:
            from scripts.lab import Lab

            from .java import RealFixture

            lab = Lab(args.java, args.private)
        with output.open("x", encoding="utf8") as handle:
            for strategy in strategies:
                config = settings.model_copy(update={"strategy": strategy})
                for case in cases:
                    fixture = RealFixture(case.fixture, lab) if lab else Fixture(case.fixture)
                    if meter:
                        meter.case_id = case.id
                        meter.strategy = strategy
                    row = await replay(case, fixture, config, planner)
                    if meter and (
                        meter.blocked or (not planner.remaining and row["outcome"] == "budget")
                    ):
                        raise SystemExit(
                            "Stopped at request boundary. Check private usage.json before continuing."
                        )
                    row["run"] = metadata["run"]
                    row["score"] = checks(case, row)
                    print(
                        json.dumps(row, ensure_ascii=False, separators=(",", ":")),
                        file=handle,
                        flush=True,
                    )
                    print(
                        strategy,
                        case.id,
                        row["outcome"],
                        "pass" if row["score"]["passed"] else row["score"],
                        flush=True,
                    )
    finally:
        if meter:
            dump_json(path / "usage.json", budget.rows(metadata["run"]))
        if lab:
            lab.close()
        if planner:
            await planner.client.close()
    table = report(path, RATES if budget else None)
    print(json.dumps({k: v for k, v in table.items() if not k.startswith("group/")}, indent=2))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--cases", type=Path, default=CASES)
    p.add_argument("--split", choices=("dev", "test", "transfer", "all"), default="all")
    p.add_argument(
        "--strategy",
        choices=("single", "multi", "hybrid", "both", "compare-hybrid"),
        default="both",
    )
    p.add_argument("--only", help="Comma-separated case IDs")
    p.add_argument("--model", choices=("mock", "openai"), default="mock")
    p.add_argument("--confirm-paid", action="store_true")
    p.add_argument(
        "--ledger", type=Path, help="Private cumulative SQLite meter for the pinned model"
    )
    p.add_argument("--budget-usd", type=int, help="Whole USD cap shared by all runs on this ledger")
    p.add_argument("--java", type=Path)
    p.add_argument("--private", type=Path)
    asyncio.run(run(p.parse_args()))


if __name__ == "__main__":
    main()
