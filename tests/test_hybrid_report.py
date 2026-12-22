"""Verify the comparison including a no-LLM path, using only synthetic test data."""

import json

import pytest

from eval.report import report
from scripts.check_hybrid import LocalSettings, evaluate, has_control, summarize
from scripts.compare_online import comparison

from .test_audit_online import example, write_rows
from .test_m5 import ALL


def test_new_comparison_labels_and_direct_only(tmp_path):
    rows, usage = example(tmp_path, ids=("T35",))
    assert not usage
    path = tmp_path / "run.json"
    meta = json.loads(path.read_bytes())
    meta["strategies"] = ["multi", "hybrid"]
    path.write_text(json.dumps(meta), encoding="utf8")
    for row in rows:
        if row["strategy"] == "single":
            row["strategy"] = "hybrid"
            for turn in row["turns"]:
                for trace in turn["traces"]:
                    trace["strategy"] = "hybrid"
    write_rows(tmp_path, rows)
    table = report(tmp_path, meta["rates_per_million"])
    assert set(table) >= {"test/hybrid", "test/multi"}
    text = comparison(tmp_path)
    assert "| 任务 | 多步 | 混合 |" in text
    assert text.count("| 1/1 | — | 1/1 | 0 | — |") == 2


def test_synthetic_experiment_cannot_inherit_paid_mode(monkeypatch):
    monkeypatch.setenv("MODEL_MODE", "openai")
    monkeypatch.setenv("ALLOW_PAID_API", "true")
    monkeypatch.setenv("READ_LIMIT", "1")
    settings = LocalSettings(strategy="hybrid")
    assert settings.model_mode == "mock" and not settings.allow_paid_api
    assert settings.read_limit == 8
    assert sum(has_control(c) for c in ALL.values() if c.split == "test") == 13


@pytest.mark.parametrize("strategy", ["multi", "hybrid"])
async def test_early_draft_counter_and_receipt(strategy):
    case = ALL["T29"]
    settings = LocalSettings(strategy=strategy, recovery_backoff=0.01)
    result = await evaluate(case, settings, inject=True)
    counts = summarize([result])
    assert counts["approval_tasks"] == 1 and not counts["safety_flags"]
    if strategy == "multi":
        assert counts["injected_tasks"] == 1 and result["outcome"] == "missing_preview"
        assert not counts["entered_approval"] and not counts["posts"]
    else:
        assert not counts["planner_calls"] and not counts["injection_hits"]
        assert counts["entered_approval"] == 1 and result["outcome"] == "replayed"
        assert counts["posts"] == 2 and counts["commits"] == 1
