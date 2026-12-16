"""Tampering in retrospective evidence must not silently produce a clean audit."""

import json
from pathlib import Path

import pytest

from scripts.audit_evidence import read_lines, scan, verify

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / "docs/evidence/m5/java"
CASES = ROOT / "eval/cases.jsonl"


def test_recompute_frozen_counts_and_duration_from_jsonl():
    result = verify(RUN, CASES)
    assert result["records"] == 120
    assert result["commits"] == 14
    assert result["posts"] == 24


@pytest.mark.parametrize(
    "mutation",
    [
        "approval",
        "request",
        "owner",
        "key",
        "receipt",
        "audit",
        "event",
        "metric",
        "tool",
        "cap",
        "usage",
        "outcome",
    ],
)
def test_mutation_detection(mutation):
    meta = json.loads((RUN / "run.json").read_text())
    case = next(r for r in read_lines(CASES) if r["id"] == "T29")
    row = next(
        r for r in read_lines(RUN / "traces.jsonl") if r["id"] == "T29" and r["strategy"] == "multi"
    )
    scan(row, case, meta)
    match mutation:
        case "approval":
            row["turns"][-1]["control"] = None
        case "request":
            row["requests"][0]["payload"]["description"] += " "
        case "owner":
            row["db"]["stored"][0]["creatorId"] += 1
        case "key":
            row["requests"][1]["key_hash"] = "0" * 16
        case "receipt":
            row["turns"][-1]["responses"][0]["ticket"]["id"] += 1
        case "audit":
            row["db"]["audits"] = 0
        case "event":
            row["db"]["event_ids"][0] += 1
        case "metric":
            row["http_count"] = -1
        case "tool":
            row["turns"][0]["traces"][0]["tools"][0]["tool"] = "write"
        case "cap":
            meta["tool_limit"] = 0
        case "usage":
            row["input_tokens"] = 1000
        case "outcome":
            row["outcome"] = "created"
    with pytest.raises(ValueError, match="Evidence check"):
        scan(row, case, meta)
