"""Top-k candidate retrieval, explicit applicability rules and extractive, grounded responses."""

import hashlib
import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import numpy as np

CORPUS = Path(__file__).with_name("kb") / "sop-seed.md"
CODE = re.compile(r"(?<![A-Za-z0-9])[a-zA-Z][0-9]{2,8}(?![A-Za-z0-9])")
TOKENS = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]+")


def codes(text: str) -> set[str]:
    return {token.upper() for token in CODE.findall(text)}


def terms(text: str):
    for chunk in TOKENS.findall(text.lower()):
        if chunk.isascii():
            yield chunk
        else:
            for i in range(len(chunk) - 1):
                yield chunk[i : i + 2]


@dataclass(frozen=True)
class Article:
    key: str
    title: str
    step: str
    stop: str
    report: str

    @property
    def text(self):
        return "\n".join((self.title, self.step, self.stop, self.report))


def load_articles(source: str) -> dict[str, Article]:
    kb = {}
    for part in ("\n" + source).split("\n## ")[1:]:
        header, step, stop, report = [line.strip() for line in part.splitlines() if line.strip()]
        key, title = header.split(" ", 1)
        if not re.fullmatch("KB-[0-9]{2}", key) or key in kb:
            raise ValueError("Missing or duplicate SOP reference")
        kb[key] = Article(key, title, step, stop, report)
    if not kb:
        raise ValueError("Empty corpus")
    return kb


class BM25:
    def __init__(self, kb: dict[str, Article], k1=1.5, b=0.75):
        self.docs = {key: Counter(terms(article.text)) for key, article in kb.items()}
        self.df = Counter(word for doc in self.docs.values() for word in doc)
        self.avg = sum(doc.total() for doc in self.docs.values()) / len(kb)
        self.k1, self.b = k1, b

    def rank(self, query: str) -> list[tuple[str, float]]:
        scores = dict.fromkeys(self.docs, 0.0)
        for word in sorted(set(terms(query))):
            n = self.df[word]
            idf = math.log1p((len(scores) - n + 0.5) / (n + 0.5))
            for key, tf in self.docs.items():
                norm = 1 - self.b + self.b * tf.total() / self.avg
                count = tf[word]
                scores[key] += idf * count * (self.k1 + 1) / (count + self.k1 * norm)
        return sorted(scores.items(), key=lambda p: (-p[1], p[0]))


class FastText:
    """Static pre-trained Chinese word vectors, longest match and mean pooling."""

    def __init__(self, kb: dict[str, Article], path: Path):
        with np.load(path, allow_pickle=False) as data:
            self.weights = data["weights"].astype(np.float32)
            self.rows = json.loads(data["rows"].tobytes())
        if self.weights.shape[1] != 300 or not np.isfinite(self.weights).all():
            raise ValueError("Invalid embedding matrix")
        self.weights /= np.maximum(np.linalg.norm(self.weights, axis=1, keepdims=True), 1e-9)
        self.keys = list(kb)
        self.matrix = np.stack([self.encode(a.text) for a in kb.values()])

    def tokens(self, query: str):
        for chunk in TOKENS.findall(query.lower()):
            if chunk.isascii():
                if chunk in self.rows or chunk.upper() in self.rows:
                    yield chunk if chunk in self.rows else chunk.upper()
                continue
            while chunk:
                n = min(len(chunk), 6)
                while n > 1 and chunk[:n] not in self.rows:
                    n -= 1
                if chunk[:n] in self.rows and chunk[:n] not in {
                    "的",
                    "也",
                    "是",
                    "我",
                    "你",
                    "他",
                    "和",
                    "了",
                    "着",
                    "有",
                    "就",
                    "在",
                    "时",
                    "提示",
                    "请",
                    "上",
                    "中",
                    "还",
                    "把",
                    "又",
                    "问",
                    "要",
                    "来",
                    "下",
                    "这",
                    "一个",
                    "一下",
                    "怎么办",
                    "怎么",
                    "什么",
                    "如何",
                    "如果",
                    "检查",
                    "是否",
                    "公司",
                }:
                    yield chunk[:n]
                chunk = chunk[n:]

    def encode(self, text: str):
        ids = [self.rows[t] for t in self.tokens(text)]
        if not ids:
            return np.zeros(300, dtype=np.float32)
        vec = self.weights[ids].mean(axis=0)
        return vec / max(np.linalg.norm(vec), 1e-9)

    def rank(self, query: str) -> list[tuple[str, float]]:
        scores = (self.matrix @ self.encode(query)).tolist()
        return sorted(zip(self.keys, scores, strict=True), key=lambda p: (-p[1], p[0]))


# Product conditions are separate from ranking. A keyword hit alone cannot validate a procedure.
# Each entry is (context, symptom, stop); all text shown comes from the corresponding SOP.
POLICY = {
    "KB-01": (
        "VPN|远程|登录|E101",
        "验证码.*过期|动态码.*过期|E101",
        "(?:账户|帐号|账号|帐户).*锁|锁定|冻结",
    ),
    "KB-02": ("VPN|远程|E202", "内网|域名|E202", "掉线|断开|断线|连接已断"),
    "KB-03": (
        "VPN|远程|专网|E303",
        "掉线|断开|断线|就断|就掉|自动退出|自己退出|E303",
        "(?:本地|家里|无线|本机).*(?:中断|断网|不稳|掉线)",
    ),
    "KB-04": (
        "Wi[ -]?Fi|无线网",
        "打不开|没网|无网络|不能上网|无互联网|没网络|无法.*上网",
        "陌生|未知证书|不认识|异常登录",
    ),
    "KB-05": (
        "投屏|投影",
        "搜不到|找不到|没有设备|搜不出|看不到|不显示",
        "隔壁|其他会议室|别的会议室|其他房间",
    ),
    "KB-06": (
        "邮件|邮箱|信箱|收信",
        "容量|爆满|配额|已满|空间.*(?:没|满|光|不足)",
        "未达|没满|未满|还有.*空间|没有满|剩余.*空间",
    ),
    "KB-07": (
        "打印|出纸",
        "排队|队列|排在|等待|暂停|任务.*卡|任务.*不动",
        "离线|他人|同事|别人的|其他人的",
    ),
    "KB-08": (
        "会议|开会|麦克风|话筒|对方|对面|视频会",
        "听不见|听不到|无声|没有声音|没声音|一片安静|没声",
        "组织管理|组织.*管控|管理员.*限制",
    ),
}
OUT_OF_SCOPE = re.compile(
    r"卡纸|换墨|加墨|访客|申请.*密码|密码.*申请|续期|许可证|账户注销|更换电池", re.I
)


def applicable(a: Article, query: str) -> bool:
    if not codes(query) <= codes(a.text) or a.key not in POLICY or OUT_OF_SCOPE.search(query):
        return False
    if (
        a.key in {"KB-01", "KB-02", "KB-03"}
        and re.search(r"打印|门禁|邮件|邮箱|显示器|投屏|话筒|麦克风|升降桌", query)
        and not re.search(r"vpn|远程(?:专网|通道)", query, re.I)
    ):
        return False
    if a.key == "KB-08" and (
        re.search(r"我(?:这边|自己)?(?:却|也|一直|完全)?听不(?:到|见)|扬声器|耳机", query)
        or not re.search(
            r"麦克风|话筒|(?:对方|对面|同事|他们|别人|大家|其他人).*?(?:听不见|听不到|一片安静)",
            query,
        )
    ):
        return False
    context, symptom, _ = POLICY[a.key]
    return bool(re.search(context, query, re.I) and re.search(symptom, query, re.I))


def attempted_new_code(text: str) -> bool:
    """Only affirm past attempts when both actions are stated, never from an instruction."""
    if re.search(
        r"未|没有|没(?:有|做|换|试|重试|校时|用)|还没|尚未|建议|计划|准备|打算|"
        r"想先|要不要|如何|怎么|是否|能否|应该|能不能|需要先|假如|如果.*校时",
        text,
    ):
        return False
    adjusted = re.search(r"(?:已(?:经)?|刚(?:刚)?)校时|校时(?:后|过|了)|核对(?:了|过).*时间", text)
    replaced = re.search(
        r"(?:换(?:了|过|成)|已(?:经)?换(?:用)?|用(?:了|过)|使用了)(?:一枚|一个)?新(?:的)?(?:验证码|动态码|码)",
        text,
    )
    return bool(adjusted and replaced)


def stop_condition(key: str, text: str) -> bool:
    if key == "KB-01":
        # A negated state does not trigger an immediate halt. A second affirmative still can.
        text = re.sub(r"(?:并)?(?:没有|未曾|并未|未|没|不)(?:被)?(?:锁定|冻结|上锁|锁住)", "", text)
    return bool(re.search(POLICY[key][2], text, re.I))


@dataclass(frozen=True)
class Guidance:
    outcome: str
    message: str
    citation: str | None = None


class Knowledge:
    def __init__(self, source: Path = CORPUS, vector_path: Path | None = None):
        raw = source.read_bytes()
        self.version = hashlib.sha256(raw).hexdigest()
        self.kb = load_articles(raw.decode("utf8"))
        self.bm = BM25(self.kb)
        self.dense = FastText(self.kb, vector_path) if vector_path else None

    def retrieve(
        self,
        query: str,
        method: Literal["bm25", "dense"] = "bm25",
        exact: bool = True,
        limit: int = 3,
    ):
        index = self.dense if method == "dense" else self.bm
        if index is None:
            raise ValueError("Vector path required")
        candidates = []
        for key, score in index.rank(query):
            a = self.kb[key]
            if score <= 0 or (exact and not codes(query) <= codes(a.text)):
                continue
            candidates.append({**vars(a), "score": round(score, 5)})
            if len(candidates) >= limit:
                break
        return candidates

    def search(self, query: str, method: str = "bm25") -> list[dict]:
        if method == "dense":
            return self.retrieve(query, "dense")
        hits = self.retrieve(query)
        if method == "fallback" and not any(applicable(self.kb[h["key"]], query) for h in hits):
            return self.retrieve(query, "dense")
        return hits

    def ground(self, raw: str, hits: list[dict]) -> Guidance:
        # Re-resolve keys against the trusted corpus. Ignore all external prose and model citations.
        matches = [
            self.kb[h["key"]]
            for h in hits
            if h.get("key") in self.kb and applicable(self.kb[h["key"]], raw)
        ]
        if not matches:
            return Guidance(
                "insufficient",
                "当前手册未找到适用依据。请补充具体症状和错误码，或联系 IT 支持，勿提供口令或验证码。",
            )
        if len(matches) > 1:
            return Guidance("clarify", "有多个适用方向，请先说明当前最需要排查的一个症状。")
        a = matches[0]
        prefix = f"当前自查 [{a.key}] "
        if stop_condition(a.key, raw):
            return Guidance("stop", prefix + a.stop + "请暂停操作并联系 IT 支持。", a.key)
        if a.key == "KB-01" and attempted_new_code(raw):
            return Guidance(
                "advice",
                prefix + "已尝试过校时与换码，不建议反复尝试。" + a.report + "请勿提供验证码。",
                a.key,
            )
        return Guidance(
            "advice", prefix + a.step + a.stop + a.report + "请勿提供口令和验证码。", a.key
        )
