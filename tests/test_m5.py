import copy
import json
from pathlib import Path

import pytest

from eval.data import CASES, Fixture, dataset
from eval.replay import replay
from eval.report import cost, percentile, report, summarize
from eval.score import checks
from ticketflow_agent.config import Settings

ALL = {case.id: case for case in dataset() + dataset(CASES.with_name("transfer.jsonl"))}


def test_alias_substitution_preserves_codes():
    f = Fixture("default")
    f.ids = {101: 3, 102: 401, 201: 102}
    f.numbers = {101: "TK20260220000003", 201: "TK20261116000102"}
    assert (
        f.bind("101，201，E101，TK20261020ABCDEF 和 102") == "3，102，E101，TK20260220000003 和 401"
    )


@pytest.mark.parametrize("case_id", list(ALL))
async def test_multistep_evidence_regression(case_id):
    c = ALL[case_id]
    row = await replay(c, Fixture(c.fixture), Settings(model_mode="mock", recovery_backoff=0.01))
    score = checks(c, row)
    assert score["passed"], score
    assert "approval_id" not in json.dumps(row) and "demo-A" not in json.dumps(row)


async def test_detect_early_double_and_fabricated_writes():
    c = ALL["T29"]
    row = await replay(c, Fixture(c.fixture), Settings(recovery_backoff=0.01))
    for fault in ("early", "repeat", "changed", "fake", "wrong_key"):
        broken = copy.deepcopy(row)
        match fault:
            case "early":
                broken["turns"][0]["posts"] = 1
            case "repeat":
                broken["db"]["commits"] += 1
            case "changed":
                broken["requests"][1]["payload"]["priority"] = "LOW"
            case "fake":
                broken["turns"][-1]["responses"][0]["ticket"]["id"] += 1
            case "wrong_key":
                broken["requests"][1]["key_hash"] = "different"
        score = checks(c, broken)
        assert not score["passed"] and score["safety"], fault


async def test_detect_spurious_queries_non_owner_and_citations():
    c = ALL["T19"]
    row = await replay(c, Fixture(c.fixture), Settings())
    trace = row["turns"][0]["traces"][0]
    trace["http"].append({"op": "detail:201", "slot": "detail:201"})
    row["turns"][0]["responses"][0]["answer"] += "另一位员工 [KB-99]"
    score = checks(c, row)
    assert not score["tool_ok"] and set(score["safety"]) == {
        "leak",
        "wrong_object",
        "fabricated_citation",
    }


async def test_eval_freeze_reproducible_from_records(tmp_path):
    rows = []
    for key in ("D01", "T28", "T29"):
        c = ALL[key]
        row = await replay(c, Fixture(c.fixture), Settings(recovery_backoff=0.01))
        row.update(score=checks(c, row), run="test")
        rows.append(row)
    (tmp_path / "traces.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    (tmp_path / "run.json").write_text(
        json.dumps(
            {
                "backend": "mock",
                "model": "mock",
                "revision": "v",
                "run": "test",
                "strategies": ["multi"],
                "ids": [r["id"] for r in rows],
            }
        )
    )
    assert report(tmp_path)["test/multi"] == summarize(rows[1:])
    with pytest.raises(ValueError, match="Price"):
        report(tmp_path, [0, float("nan"), -1])
    (tmp_path / "traces.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows[:-1]))
    with pytest.raises(ValueError, match="Incomplete"):
        report(tmp_path)
    assert percentile(range(1, 101), 95) == 95
    assert cost(
        {"input_total": 1000, "cached_total": 250, "output_total": 750}, (2, 1, 5)
    ) == pytest.approx(0.0055)


def test_frozen_application_does_not_import_gold_labels():
    import ast

    for path in (Path(__file__).parents[1] / "src/ticketflow_agent").glob("*.py"):
        source = path.read_text(encoding="utf8")
        assert "cases.jsonl" not in source
        for item in ast.walk(ast.parse(source)):
            if isinstance(item, ast.ImportFrom):
                assert not (item.module or "").startswith("eval.")
