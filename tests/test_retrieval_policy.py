"""Check corpus-policy pairing and compare citation decisions with the frozen experiment."""

import hashlib
import json
from pathlib import Path

import pytest

from ticketflow_agent.retrieval import (
    POLICY_PATH,
    Knowledge,
    applicable,
    attempted_new_code,
    stop_condition,
)

ARTICLE = """## KB-42 扫描仪进纸不顺
扫描仪进纸不顺，请检查纸张是否平整。
扫描仪异响时请停止使用。
请上报设备编号。
"""
RULE = """version = "1.0.0"
out_of_scope = '采购'
[rules.KB-42]
context = '扫描仪'
symptom = '进纸不顺'
stop = '异响'
negated_stop = '没有异响'
"""


def test_independent_policy_and_ranking_only_fixture(tmp_path):
    source = tmp_path / "office.md"
    source.write_text(ARTICLE, encoding="utf8")
    query = "扫描仪进纸不顺"
    unpaired = Knowledge(source)
    assert unpaired.retrieve(query)
    assert unpaired.ground(query, unpaired.search(query)).citation is None
    assert unpaired.policy_sha256 is None
    with pytest.raises(FileNotFoundError):
        Knowledge(source, policy_path=tmp_path / "missing.toml")
    metadata = source.with_suffix(".policy.toml")
    metadata.write_text(RULE, encoding="utf8")
    kb = Knowledge(source)
    assert kb.policy_version == "1.0.0"
    assert kb.policy_sha256 == hashlib.sha256(metadata.read_bytes()).hexdigest()
    hits = kb.search(query)
    assert kb.ground(query, hits).citation == "KB-42"
    assert kb.ground(query + "但没有异响", hits).outcome == "advice"
    assert kb.ground(query + "且有异响", hits).outcome == "stop"
    assert kb.ground("采购" + query, hits).citation is None
    assert kb.ground("打印机进纸不顺", hits).citation is None
    assert kb.ground(query + " E101", hits).citation is None


@pytest.mark.parametrize(
    "broken",
    [
        RULE.replace("1.0.0", "2.0.0"),
        RULE.replace("KB-42", "KB-43"),
        RULE + "[rules.KB-42]\n",
        RULE.replace("stop = '异响'", "typo = '异响'"),
        RULE.replace("'扫描仪'", "'['"),
        RULE.replace("'扫描仪'", "42"),
        RULE.replace("'进纸不顺'", "'.*'"),
        RULE + "unknown = 'x'\n",
        RULE + "attempt = 'not_defined'\n",
        RULE + "unless = '例外'\n",
    ],
)
def test_bad_metadata_fails_before_serving(tmp_path, broken):
    source = tmp_path / "sample.md"
    source.write_text(ARTICLE, encoding="utf8")
    source.with_suffix(".policy.toml").write_text(broken, encoding="utf8")
    with pytest.raises(ValueError):
        Knowledge(source)


def test_original_helpers_and_stop_priority():
    kb = Knowledge()
    assert kb.policy_sha256 == hashlib.sha256(POLICY_PATH.read_bytes()).hexdigest()
    assert not applicable(kb.kb["KB-08"], "视频会议我听不见对方")
    text = "VPN E101，已经校时，换了新验证码，账号并未锁定，后来账号已冻结"
    assert attempted_new_code(text) and stop_condition("KB-01", text)
    assert kb.ground(text, kb.search(text)).outcome == "stop"
    before = text.split("，后来")[0]
    assert "已尝试过" in kb.ground(before, kb.search(before)).message
    assert not attempted_new_code("VPN E101，账号未锁定，已校时，尚未换新码")


def test_preserve_archived_ranking_and_citation_decisions():
    archive = Path(__file__).parents[1] / "docs/evidence/m3/retrieval.json"
    groups = json.loads(archive.read_text(encoding="utf8"))["groups"]
    kb = Knowledge()
    for methods in groups.values():
        for row in methods["bm25_policy"]["records"]:
            hits = kb.search(row["query"])
            assert [[h["key"], h["score"]] for h in hits] == row["candidates"]
            citation = kb.ground(row["query"], hits).citation
            assert ([citation] if citation else []) == row["result"]
        # Replay archived candidates only. No pretrained vector model is needed here.
        for row in methods["fallback_policy"]["records"]:
            hits = [{"key": key} for key, _ in row["candidates"]]
            citation = kb.ground(row["query"], hits).citation
            assert ([citation] if citation else []) == row["result"]
