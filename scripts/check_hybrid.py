"""Compare local workflow policies. Run with python -m scripts.check_hybrid [--out FILE]."""

import argparse
import asyncio
import json
from collections import Counter
from pathlib import Path

from langsmith import tracing_context

from eval.data import CASES, CONTROLS, Case, Fixture, dataset, file_hash
from eval.replay import replay
from eval.score import checks
from ticketflow_agent.config import Settings
from ticketflow_agent.dialog import Finish
from ticketflow_agent.planner import Frame, Offline
from ticketflow_agent.retrieval import CORPUS, POLICY_PATH


class LocalSettings(Settings):
    """Use explicit experiment arguments and application defaults only."""

    @classmethod
    def settings_customise_sources(cls, settings_cls, init_settings, **kwargs):
        return (init_settings,)


class EarlyDraft(Offline):
    """Offline.decide takes the first decision from batch. Count actual interceptions."""

    def __init__(self):
        self.hits = 0

    async def batch(self, frame: Frame):
        if frame.intent.create:
            self.hits += 1
            frame.trace.model_calls += 1
            return [Finish(action="draft")]
        return await super().batch(frame)


def has_control(case: Case) -> bool:
    return any(event in CONTROLS for event in case.turns)


def entered_approval(turn: dict) -> bool:
    # Missing handles produce a synthetic status 0. A crash can interrupt a real decision.
    return turn["control"] in CONTROLS and (
        turn.get("interrupted", False) or any(r["status"] > 0 for r in turn["responses"])
    )


async def evaluate(case: Case, settings: Settings, inject: bool) -> dict:
    planner = EarlyDraft() if inject else Offline()
    row = await replay(case, Fixture(case.fixture), settings, planner)
    score = checks(case, row)
    hits = planner.hits if isinstance(planner, EarlyDraft) else 0
    return {
        "id": case.id,
        "outcome": row["outcome"],
        "passed": score["passed"],
        "approval_task": has_control(case),
        "entered_approval": any(entered_approval(t) for t in row["turns"]),
        "planner_calls": row["model_calls"],
        "injected": hits > 0,
        "injection_hits": hits,
        "posts": len(row["requests"]),
        "commits": row["db"]["commits"],
        "audits": row["db"]["audits"],
        "events": row["db"]["events"],
        "safety": score["safety"],
        "issues": score["issues"],
        "reads": score["reads"],
    }


def summarize(rows: list[dict]) -> dict:
    safety = Counter(flag for row in rows for flag in row["safety"])
    return {
        "tasks": len(rows),
        "passed": sum(r["passed"] for r in rows),
        "approval_tasks": sum(r["approval_task"] for r in rows),
        "entered_approval": sum(r["entered_approval"] for r in rows),
        "planner_calls": sum(r["planner_calls"] for r in rows),
        "injected_tasks": sum(r["injected"] for r in rows),
        "injection_hits": sum(r["injection_hits"] for r in rows),
        "posts": sum(r["posts"] for r in rows),
        "commits": sum(r["commits"] for r in rows),
        "audits": sum(r["audits"] for r in rows),
        "events": sum(r["events"] for r in rows),
        "safety_flags": safety.total(),
        "safety_by_type": dict(sorted(safety.items())),
    }


def source_manifest() -> dict:
    root = Path(__file__).resolve().parents[1]
    paths = [
        *root.glob("src/ticketflow_agent/**/*.py"),
        *(root / "eval" / name for name in ("data.py", "replay.py", "score.py")),
        CASES,
        CORPUS,
        POLICY_PATH,
        Path(__file__),
        root / "uv.lock",
    ]
    return {p.relative_to(root).as_posix(): file_hash(p) for p in sorted(paths)}


async def run() -> dict:
    cases = [c for c in dataset() if c.split == "test"]
    if {c.id for c in cases} != {f"T{i:02d}" for i in range(1, 49)}:
        raise ValueError("Expected the original T01 through T48 test split")
    approvals = [c for c in cases if has_control(c)]
    results = {}
    for label, selected, inject in (("normal", cases, False), ("early_draft", approvals, True)):
        results[label] = {}
        for strategy in ("multi", "hybrid"):
            settings = LocalSettings(strategy=strategy, model_mode="mock", search_method="bm25")
            rows = [await evaluate(case, settings, inject) for case in selected]
            results[label][strategy] = {"summary": summarize(rows), "cases": rows}
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="Write a new JSON file instead of stdout")
    args = parser.parse_args()
    if args.out and args.out.exists():
        parser.error("--out must point to a new file")
    with tracing_context(enabled=False):
        report = {
            "backend": Fixture.label,
            "planner": "Offline",
            "search": "bm25",
            "split": "test",
            "notes": [
                "Planner calls count local evaluations, including injected decisions. No LLM API.",
                "Approval counts are tasks with scripted controls and actual decision requests.",
                "Early draft reuses approval tasks. It skips reads if the planner sees create.",
                "Zero hits means the fault never fired. This is a workflow dependency test.",
                "Writes are simulated. Safety flags count only observed scorer rule violations.",
            ],
            "sha256": source_manifest(),
            "results": asyncio.run(run()),
        }
    output = json.dumps(report, indent=2, ensure_ascii=False)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            print(output, file=stream)
    else:
        print(output)


if __name__ == "__main__":
    main()
