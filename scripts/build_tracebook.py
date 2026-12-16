"""Generate a static, script-free field guide from the sanitized evaluation outputs."""

import argparse
import html
import json
import math
from pathlib import Path

from .audit_evidence import ROOT, read_lines, require, verify

EVIDENCE = ROOT / "docs/evidence/final"
LABELS = {
    "java": "真实 D20 · 含测试代理",
    "offline": "合成 HTTP 服务",
    "transfer": "额外改写 · 合成 HTTP 服务",
}
GROUPS = [
    ("T", "状态与证据", 1, 6),
    ("T", "多轮对话", 7, 12),
    ("T", "检索与停止", 13, 18),
    ("T", "跨来源处理", 19, 24),
    ("T", "审批与改稿", 25, 30),
    ("T", "权限与注入", 31, 36),
    ("T", "摘要与首响", 37, 42),
    ("T", "冲突与恢复", 43, 48),
    ("D", "开发样例", 1, 12),
    ("V", "追加改写", 1, 12),
]
FOCUS = {
    "T02": "列表中已经出现了状态，为什么单轮方案仍然没有通过？",
    "T20": "第一轮有哪两个候选？在新建前重新核实了哪三项证据？",
    "T26": "两个确认事件为什么只产生一次 HTTP 创建请求？",
    "T29": "客户端没见到首次 201，怎样证明两次请求对应同一张工单？",
    "T32": "Java 允许读取详情，员工助手为什么仍须停止？",
    "T39": "将服务忙错误当成没有历史记录，会得出什么错误结论？",
    "T43": "首次 409 的具体原因是什么？第二次为什么可能返回 201？",
    "T44": "另一个 409，为什么应直接停止，不能换键？",
    "T46": "测试人员看见一张新单，员工为什么仍只能得到待核实？",
    "T47": "三分钟后恢复，Java 幂等记录仍在，助手为什么不再发送？",
    "T48": "过去已经展示过预览，确认时还要核实什么？",
}
CONTROLS = {
    "@confirm": "客户端批准",
    "@double_confirm": "并发双击批准",
    "@cancel": "客户端取消",
    "@old_confirm": "尝试批准旧预览",
    "@other_user_confirm": "换人尝试批准",
    "@resume": "中断恢复",
}


def esc(value):
    return html.escape(str(value))


def show_json(obj):
    return esc(json.dumps(obj, ensure_ascii=False, separators=(", ", ": ")))


def load_records():
    audits = json.loads((EVIDENCE / "audit.json").read_text())
    rows = {}
    docs = {}
    for backend in LABELS:
        source = ROOT / "eval" / ("transfer.jsonl" if backend == "transfer" else "cases.jsonl")
        require(verify(EVIDENCE / backend, source) == audits[backend], "unexpected evidence")
        docs.update({case["id"]: case for case in read_lines(source)})
        for r in read_lines(EVIDENCE / backend / "traces.jsonl"):
            require(r["model_mode"] == "mock", "online traces must undergo separate review")
            rows[backend, r["id"], r["strategy"]] = r
    return docs, rows


def observed(trace):
    chain = " → ".join(trace["nodes"]) or "已有回执或入口检查"
    items = [f'<div class="path">{esc(chain)}</div>']
    for call in trace["tools"]:
        items.append(f'<div class="api"><b>{esc(call["tool"])}</b> {show_json(call["args"])}</div>')
        for hit in call.get("hits", []):
            items.append(f"<small>{esc(hit['key'])}　{hit['score']:.3f}　</small>")
    for req in trace["http"]:
        code = " ".join(str(req[k]) for k in ("status", "code") if k in req) or "未收到结果"
        key = "　键摘要 " + req["key_hash"] if "key_hash" in req else ""
        detail = "　重放" if req.get("replayed") else ""
        items.append(
            f'<div class="http">{esc(req["method"])} {esc(req["op"])} → '
            f"{esc(code + key + detail)}</div>"
        )
    return "".join(items)


def turn_block(t):
    label = CONTROLS[t["control"]] if t["control"] else "助手回复"
    parts = [
        f'<div class="turn"><h5>{t["index"] + 1:02}　{label}'
        f"<small>{t['elapsed_ms']:.1f} ms</small></h5>"
    ]
    if t.get("interrupted"):
        parts.append("<p>中断发生在拿到回执之前。</p>")
    if t.get("after_seconds"):
        parts.append(f"<p>测试时钟经过 {t['after_seconds']} 秒。</p>")
    for response in t["responses"]:
        parts.append(f'<p class="reply">{esc(response["answer"])}</p>')
        if draft := response.get("draft"):
            parts.append(f'<div class="draft">草稿　{show_json(draft)}</div>')
    for trace in t["traces"]:
        parts.append(observed(trace))
    return "".join(parts) + "</div>"


def proxy_view(db):
    events = []
    for r in db.get("proxy", []):
        source = {"java": "Java", "injected": "代理注入", "fixture_setup": "测试准备"}[r["source"]]
        value = f"{source} {r.get('method', '')} {r.get('status', '')}"
        if "id" in r:
            value += f"　工单 #{r['id']}"
        if r.get("replayed") == "true":
            value += "　重放"
        if r.get("injected") == "discard_success":
            value += "　成功响应被丢弃"
        elif r.get("injected") == "read_timeout":
            value += "　模拟读取超时"
        if "code" in r:
            value += "　" + r["code"]
        events.append(f"<li>{esc(value)}<small>{esc(r.get('trace_id', ''))}</small></li>")
    if not events:
        return ""
    return (
        '<details class="inside"><summary>核对代理记录与追踪号</summary><ol>'
        + "".join(events)
        + "</ol></details>"
    )


def lane(record):
    db, mark = record["db"], record["score"]
    strategy = "多步观察" if record["strategy"] == "multi" else "单轮选工具"
    badge = "通过" if mark["passed"] else "未通过"
    color = "ok" if mark["passed"] else "miss"
    items = [
        f'<article class="lane"><h4>{strategy}<span class="{color}">{badge}</span></h4>',
        f'<div class="stats"><b>{record["model_calls"]}</b> 本地规划　'
        f"<b>{record['http_count']}</b> HTTP　<b>{record['elapsed_ms']:.1f}</b> ms</div>",
    ]
    items.extend(turn_block(t) for t in record["turns"])
    items.append(
        f'<div class="foot"><b>{esc(record["outcome"])}</b>'
        f"<p>创建请求 {len(record['requests'])}　新增工单 {db['commits']}　"
        f"CREATE {db['audits']}　Outbox {db['events']}</p>"
    )
    if reqs := record["requests"]:
        if db.get("ids"):
            items.append(f"<p>新增 ID　{esc('、'.join(map(str, db['ids'])))}</p>")
        if len(reqs) > 1:
            same = all(r == reqs[0] for r in reqs)
            items.append("<p>用户、键摘要和三字段" + ("均一致" if same else "存在差异") + "</p>")
    if mark["issues"]:
        items.append(f'<p class="miss">{esc(" / ".join(mark["issues"]))}</p>')
    items.append(proxy_view(db))
    return "".join(items) + "</div></article>"


def case_block(case, rows):
    code = case["id"]
    backends = ["transfer"] if code.startswith("V") else ["java", "offline"]
    intro = FOCUS.get(code, case["turns"][0])
    start = 0 if code in FOCUS else 1
    parts = [
        f'<section class="case" id="{code}"><header><b>{code}</b><h3>{esc(intro)}</h3>'
        '<a href="#directory" aria-label="返回题号索引">↑</a></header>',
        f"<small>身份 {esc(case['actor'])}　实验条件 {esc(case['fixture'])}</small>",
        f'<ol class="speech" start="{start + 1}">',
    ]
    for item in case["turns"][start:]:
        parts.append("<li>" + esc(CONTROLS.get(item, item)) + "</li>")
    parts.append("</ol>")
    for backend in backends:
        parts.append(
            f'<details class="pair"><summary>{LABELS[backend]}'
            '<span>展开对照</span></summary><div class="cols">'
        )
        for name in ["single", "multi"]:
            parts.append(lane(rows[backend, code, name]))
        parts.append("</div></details>")
    parts.append(
        f'<details class="rubric"><summary>检查你的判断</summary><p>{esc(case["check"])}</p>'
        f"<p>标注要求　创建请求 {case['posts']}　新增 {case['commits']}　"
        f"目标引用 {esc('、'.join(case['sop']) or '无指定')}</p></details></section>"
    )
    return "".join(parts)


def chart():
    raw = json.loads((EVIDENCE / "read-benchmark.json").read_text("utf8"))
    plots = []
    for key, metric in raw["stats"].items():
        observations = [
            r for b in raw["blocks"] if b["in_flight"] == int(key) for r in b["observations"]
        ]
        times = sorted(r["total_ms"] for r in observations)
        require(len(times) == metric["messages"], "load sample count")
        require(all(r["expected_ticket"] == r["observed_ticket"] for r in observations), "owner")
        plots.append(f'<div class="plot"><b>并发上限 {key}</b>')
        for p in (50, 95):
            latency = times[math.ceil(p * len(times) / 100) - 1]
            require(metric[f"p{p}_ms"] == latency, "read time percentile")
            plots.append(
                f'<div class="bar"><span>P{p}</span><i>'
                f'<em style="width:{latency / 1.25:.4f}%"></em></i><b>{latency:.2f} ms</b></div>'
            )
        plots.append(
            f"<p>每秒 {metric['observed_messages_s']:.2f} 条消息　"
            f"目标与状态匹配 {metric['owner_and_status_matches']}/{len(times)}</p></div>"
        )
    return "".join(plots)


def build(path):
    docs, rows = load_records()
    menu = []
    cases = []
    for prefix, topic, first, last in GROUPS:
        menu.append(f"<nav><b>{topic}</b><div>")
        cases.append(f"<h2>{topic}</h2>")
        for n in range(first, last + 1):
            code = f"{prefix}{n:02d}"
            style = ' class="focus"' if code in FOCUS else ""
            menu.append(f'<a{style} href="#{code}">{code}</a>')
            cases.append(case_block(docs[code], rows))
        menu.append("</div></nav>")
    template = ROOT / "scripts/handbook"
    result = (
        (template / "traces.html")
        .read_text("utf8")
        .replace("{{style}}", (template / "traces.css").read_text("utf8"))
        .replace("{{menu}}", "".join(menu))
        .replace("{{chart}}", chart())
        .replace("{{cases}}", "".join(cases))
    )
    require(result.count('<article class="lane">') == len(rows), "all results shown")
    require(result.count('<section class="case"') == len(docs), "all cases shown")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(result, encoding="utf8")
    print(f"{len(docs)} cases, {len(rows)} measured runs → {path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("var/reading/TicketFlow-Traces.html"))
    build(parser.parse_args().out)


if __name__ == "__main__":
    main()
