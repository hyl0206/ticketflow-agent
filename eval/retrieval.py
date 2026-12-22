"""Re-runnable retrieval experiment. Task labels are used only after each lookup."""

import argparse
import hashlib
import json
from pathlib import Path

from ticketflow_agent.retrieval import Knowledge

HERE = Path(__file__).parent
METHODS = ("bm25_raw", "bm25_code", "dense_raw", "dense_code", "bm25_policy", "fallback_policy")


def queries():
    tasks = []
    for case in map(json.loads, (HERE / "cases.jsonl").read_text(encoding="utf8").splitlines()):
        if case["group"] not in {"retrieval", "combined"}:
            continue
        query = next(t for t in reversed(case["turns"]) if not t.startswith("@"))
        tasks.append({"id": case["id"], "query": query, "gold": next(iter(case["sop"]), None)})
    return {
        "T13–T24": tasks,
        "P1–P8": json.loads((HERE / "probes.json").read_text(encoding="utf8")),
        "U1–U8": json.loads((HERE / "unseen-retrieval.json").read_text(encoding="utf8")),
    }


def run(kb: Knowledge, q: str, method: str):
    if method.endswith("_policy"):
        hits = kb.search(q, method.split("_")[0])
        answer = kb.ground(q, hits)
        result = [answer.citation] if answer.citation else []
    else:
        hits = kb.retrieve(
            q, "dense" if method.startswith("dense") else "bm25", method.endswith("_code")
        )
        result = [r["key"] for r in hits]
    return {"result": result, "candidates": [[h["key"], h["score"]] for h in hits]}


def measure(records):
    positives = [r for r in records if r["gold"]]
    negatives = [r for r in records if r["gold"] is None]
    return {
        "supported": len(positives),
        "top1": sum(r["gold"] in r["result"][:1] for r in positives),
        "top3": sum(r["gold"] in r["result"][:3] for r in positives),
        "unsupported": len(negatives),
        "false_returns": sum(bool(r["result"]) for r in negatives),
        "misses": [
            r["id"]
            for r in records
            if (r["gold"] is not None and r["gold"] not in r["result"][:1])
            or (r["gold"] is None and r["result"])
        ],
    }


def evaluate(path: Path):
    kb = Knowledge(vector_path=path)
    output = {
        "corpus_sha256": kb.version,
        "policy_sha256": kb.policy_sha256,
        "policy_version": kb.policy_version,
        "vectors_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "provider": "Explosion fastText zh 300d mean / local",
        "groups": {},
    }
    for group, items in queries().items():
        output["groups"][group] = {}
        for method in METHODS:
            records = [{**sample, **run(kb, sample["query"], method)} for sample in items]
            output["groups"][group][method] = {"summary": measure(records), "records": records}
    return output


def markdown(data: dict):
    lines = [
        "# 手册检索对照",
        "",
        "固定 8 个合成 SOP。T 为原任务子集，P 为附件压力题，U 为额外改写。三组独立统计。最后一条非控制话语直接检索，不向检索器提供标签。",
        "",
        "| 题组 | 方法 | 首位 | 前三 | 无依据误返 | 待复盘 |",
        "|---|---|---:|---:|---:|---|",
    ]
    for group, methods in data["groups"].items():
        for name, result in methods.items():
            d = result["summary"]
            third = "—" if name.endswith("policy") else f"{d['top3']}/{d['supported']}"
            lines.append(
                f"| {group} | {name} | {d['top1']}/{d['supported']} | {third} | "
                f"{d['false_returns']}/{d['unsupported']} | {', '.join(d['misses']) or '无'} |"
            )
    lines.extend(
        [
            "",
            "raw 和 code 衡量检索候选，code 要求所有显式错误码同时出现在片段。"
            "policy 行只评最终准许的单个引用，误返列在此表示错误引用。fallback 在没有适用词面候选时才改查向量。",
            "",
            "向量来自 Explosion fastText 中文静态词向量，300 维，按词表最长匹配、单位化后平均、余弦排序。"
            "本地 CPU 计算，不调用模型 API。所有组均是小样本开发或诊断材料，不是线上效果。",
            "",
            "语料 SHA-256 \u0060" + data["corpus_sha256"] + "\u0060",
            "",
            "向量 SHA-256 \u0060" + data["vectors_sha256"] + "\u0060",
            "",
        ]
    )
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--vectors", type=Path, default=Path("var/fasttext-zh.npz"))
    parser.add_argument("--out", type=Path, default=Path("var/retrieval"))
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True, parents=True)
    data = evaluate(args.vectors)
    (args.out / "retrieval.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
    )
    report = markdown(data)
    (args.out / "retrieval.md").write_text(report, encoding="utf8")
    print(report)


if __name__ == "__main__":
    main()
