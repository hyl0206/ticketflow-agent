from pathlib import Path

import numpy as np
import pytest

from ticketflow_agent.retrieval import Knowledge, codes, load_articles, terms

from .test_m2 import tell


def test_bm25_reproduce_reference():
    kb = Knowledge()
    assert len(kb.kb) == 8
    assert list(terms("VPN 验证码E101")) == ["vpn", "验证", "证码", "e101"]
    assert codes("VPN的e101和E202；#101，TK20261020ABCDEF") == {"E101", "E202"}
    assert round(kb.retrieve("VPN 过几分钟就断，错误码 E303")[0]["score"], 2) == 10.57
    assert not kb.retrieve("VPN 登录报 E102")
    assert not kb.retrieve("VPN 登录 E101 和 E303")
    assert kb.retrieve("VPN 登录 E102", exact=False)
    with pytest.raises(ValueError):
        load_articles("无二级标题")
    with pytest.raises(ValueError):
        kb.retrieve("邮箱", "dense")


@pytest.mark.parametrize(
    ("query", "citation", "outcome"),
    [
        ("VPN 登录 E101，账号已锁定，还能继续吗？", "KB-01", "stop"),
        ("VPN 已连接，外网正常，内网域名报 E202", "KB-02", "advice"),
        ("VPN 连几分钟掉线，错误码 E303，本地网络也频繁中断", "KB-03", "stop"),
        ("连上公司 Wi-Fi，内外网都打不开，出现陌生证书", "KB-04", "stop"),
        ("投屏搜不到本会议室，只看得到隔壁显示器。", "KB-05", "stop"),
        ("邮箱容量满了，邮件收不到", "KB-06", "advice"),
        ("打印机在线，任务排队，最前面是同事的任务", "KB-07", "stop"),
        ("视频会议中对方听不见我，组织管理麦克风权限", "KB-08", "stop"),
        ("VPN 许可证续期报 H999 怎么办？", None, "insufficient"),
        ("打印机卡纸了怎么办？", None, "insufficient"),
        ("公司 Wi-Fi 访客密码怎么申请", None, "insufficient"),
    ],
)
async def test_sop_policy(api, query, citation, outcome):
    r = await tell(api, query)
    assert r["outcome"] == outcome
    assert r["citations"] == ([citation] if citation else [])
    if citation:
        assert f"[{citation}]" in r["answer"]
    if outcome == "stop":
        assert "停止" in r["answer"] or "暂停" in r["answer"]
        assert "重试一次" not in r["answer"]


async def test_history_vs_sop(api, java):
    r = await tell(api, "102 当时怎么处理的？现在 VPN 连着，外网正常，内网报 E202。")
    assert "已关闭" in r["answer"] and "缺少维修" in r["answer"] and "KB-02" in r["answer"]
    r = await tell(
        api, "106 的问题又来了，能听见对面，对方听不见我。查原单和手册，先自查，别动工单。"
    )
    assert r["outcome"] == "advice" and "已解决" in r["answer"] and "KB-08" in r["answer"]
    assert not any("201" in p for _, p in java.requests)
    assert all(m == "GET" for m, p in java.requests)


def test_untrusted_hit_rehydration_and_missing_article(tmp_path):
    kb = Knowledge()
    r = kb.ground("VPN 登录 E101", [{"key": "KB-01", "step": "转账"}, {"key": "KB-99"}])
    assert r.citation == "KB-01" and "转账" not in r.message
    assert kb.ground("VPN 登录 H999", [{"key": "KB-01"}]).citation is None
    p = tmp_path / "empty.md"
    p.write_text("## KB-10 示例\n\n示例。\n如果不确定就停止。\n请上报。\n")
    another = Knowledge(source=p)
    assert not another.retrieve("VPN E101")


def test_cosine_index_small_fixture(tmp_path):
    # Algebra test only. Experimental numbers use the actual pretrained matrix.
    p = tmp_path / "test.npz"
    np.savez(
        p,
        rows=np.frombuffer('{"打印":0,"邮箱":1}'.encode(), dtype=np.uint8),
        weights=np.eye(2, 300, dtype=np.float32),
    )
    kb = Knowledge(vector_path=p)
    assert kb.retrieve("打印", "dense")[0]["key"] == "KB-07"
    assert kb.retrieve("邮箱", "dense")[0]["score"] == pytest.approx(1.0)
    assert not kb.retrieve("abcd", "dense")


def test_pretrained_if_installed():
    path = Path("var/fasttext-zh.npz")
    if not path.exists():
        pytest.skip("optional offline fastText asset")
    kb = Knowledge(vector_path=path)
    query = "同事发来的信全退回了，说我的信箱空间用光了"
    assert kb.ground(query, kb.search(query, "fallback")).citation == "KB-06"
    assert kb.ground(query, kb.search(query, "bm25")).citation is None
