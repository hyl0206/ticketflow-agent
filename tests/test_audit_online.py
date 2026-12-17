"""Offline mutation tests. Invented meter rows exist only in pytest's temporary directories."""

import json
from pathlib import Path

import pytest

from eval.report import report
from scripts.audit_online import MODEL, verify

FIXTURES = Path(__file__).resolve().parents[1] / "docs/evidence/final"


def example(folder, backend="offline", ids=("T29", "T35")):
    source = FIXTURES / backend
    meta = json.loads((source / "run.json").read_text())
    meta.update(model=MODEL, ids=list(ids), rates_per_million=[0.75, 0.075, 4.5])
    usage, rows = [], []
    for line in (source / "traces.jsonl").read_text().splitlines():
        row = json.loads(line)
        if row["id"] not in ids:
            continue
        rows.append(row)
        row["model_mode"] = "openai"
        for turn in row["turns"]:
            for trace in turn["traces"]:
                trace["mode"] = "openai"
                for _ in range(trace["model_calls"]):
                    tokens = {"input_tokens": 2000, "cached_tokens": 1000, "output_tokens": 100}
                    usage.append(
                        {
                            "id": len(usage) + 1,
                            "model": MODEL,
                            "service_tier": "default",
                            "run": meta["run"],
                            "case_id": row["id"],
                            "strategy": row["strategy"],
                            "status": "completed",
                            "http_status": 200,
                            "cost_nano_usd": 1_275_000,
                            "elapsed_ms": 0.001,
                            **tokens,
                        }
                    )
                    for key, value in tokens.items():
                        trace[key] += value
                        row[key] += value
    (folder / "run.json").write_text(json.dumps(meta))
    (folder / "usage.json").write_text(json.dumps(usage))
    write_rows(folder, rows)
    report(folder, meta["rates_per_million"])
    return rows, usage


def write_rows(folder, rows):
    (folder / "traces.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


@pytest.mark.parametrize("backend", ["offline", "java", "transfer"])
def test_reconcile_with_report_for_all_archived_paths(tmp_path, backend):
    ids = json.loads((FIXTURES / backend / "run.json").read_text())["ids"]
    rows, usage = example(tmp_path, backend, ids)
    result = verify(tmp_path)
    assert result["overall"]["n"] == len(rows)
    assert result["overall"]["model_calls"] == len(usage)
    assert result["overall"]["cost_nano_usd"] == 1_275_000 * len(usage)
    assert result["overall"]["direct_paths"] == sum(not r["model_calls"] for r in rows)
    for strategy, counts in result["strategies"].items():
        calls = len([r for r in usage if r["strategy"] == strategy])
        assert counts["model_calls"] == calls
        assert counts["input_tokens"] == 2000 * calls
        assert counts["output_tokens"] == 100 * calls
        assert counts["cached_tokens"] == 1000 * calls
        assert counts["cost_nano_usd"] == 1_275_000 * calls


def test_no_preview_no_send_is_a_valid_failed_task(tmp_path):
    rows, _ = example(tmp_path)
    bad = rows[0]
    initial, control = bad["turns"]
    initial["responses"][0].pop("draft")
    initial["responses"][0]["outcome"] = initial["traces"][0]["outcome"] = "clarify"
    control.update(posts=0, traces=[], responses=[{"status": 0, "outcome": "missing_preview"}])
    bad.update(
        outcome="missing_preview",
        requests=[],
        http_count=len(initial["traces"][0]["http"]),
        db=rows[1]["db"],
    )
    bad["score"].update(passed=False, tool_ok=False, issues=["missing approval preview"])
    write_rows(tmp_path, rows)
    report(tmp_path, (0.75, 0.075, 4.5))
    result = verify(tmp_path)
    assert result["overall"]["passed"] == 3
    assert result["strategies"]["single"]["commits"] == 0


@pytest.mark.parametrize(
    "field,value",
    [
        ("cost_nano_usd", 1_275_001),
        ("run", "other"),
        ("case_id", "T35"),
        ("strategy", "multi"),
        ("model", "mock"),
        ("status", "incomplete"),
        ("service_tier", "priority"),
        ("input_tokens", True),
        ("cached_tokens", 2001),
        ("output_tokens", -1),
        ("elapsed_ms", float("inf")),
        ("http_status", 429),
        ("id", 2),
    ],
)
def test_request_tampering(tmp_path, field, value):
    _, usage = example(tmp_path)
    usage[0][field] = value
    (tmp_path / "usage.json").write_text(json.dumps(usage))
    with pytest.raises(ValueError):
        verify(tmp_path)


@pytest.mark.parametrize(
    "change",
    [
        "preview",
        "auth",
        "receipt",
        "event",
        "key",
        "approve",
        "calls",
        "tokens",
        "duplicate",
        "summary",
        "cost",
        "mixed",
    ],
)
def test_trace_tampering(tmp_path, change):
    rows, _ = example(tmp_path)
    row = rows[0]
    match change:
        case "preview":
            row["turns"][0]["responses"][0]["draft"]["description"] += "!"
        case "auth":
            row["turns"][1]["traces"][0]["http"][0]["status"] = 401
        case "receipt":
            row["turns"][1]["responses"][0]["ticket"]["id"] += 1
        case "event":
            row["db"]["events"] = 0
        case "key":
            row["requests"][1]["key_hash"] = "0" * 16
        case "approve":
            row["turns"][1]["control"] = "@cancel"
        case "calls":
            row["model_calls"] += 1
        case "tokens":
            row["turns"][0]["traces"][0]["input_tokens"] += 1
        case "duplicate":
            rows[1] = row
        case "summary" | "cost":
            path = tmp_path / "summary.json"
            data = json.loads(path.read_text())
            if change == "summary":
                data["group/approval/single"]["tokens"] += 1
            else:
                data["test/single"]["estimated_usd"] += 1e-9
            path.write_text(json.dumps(data))
        case "mixed":
            row["run"] = "other"
    write_rows(tmp_path, rows)
    with pytest.raises(ValueError):
        verify(tmp_path)


def test_entire_run_can_have_zero_model_calls(tmp_path):
    _, usage = example(tmp_path, ids=("T35",))
    result = verify(tmp_path)["overall"]
    assert usage == []
    assert result["n"] == result["direct_paths"] == 2
    assert result["model_calls"] == result["cost_nano_usd"] == 0


def test_compare_active_and_direct_and_reject_double_billing(tmp_path):
    from scripts.compare_online import aggregate, comparison

    _, usage = example(tmp_path)
    markdown = comparison(tmp_path)
    assert markdown.count("| 2/2 | 1/1 | 1/1 |") == 2
    assert "两组都通过 2 题" in markdown
    assert aggregate([tmp_path])["total"]["cost_nano_usd"] == 1_275_000 * len(usage)
    with pytest.raises(ValueError, match="duplicate batch"):
        aggregate([tmp_path, tmp_path])


def test_compare_reports_failures_and_direct_only(tmp_path):
    from scripts.compare_online import comparison

    example(tmp_path, ids=("T02",))
    assert "工具或证据不匹配" in comparison(tmp_path)
    example(tmp_path, ids=("T35",))
    assert comparison(tmp_path).count("| 1/1 | — | 1/1 | 0 | — |") == 2
