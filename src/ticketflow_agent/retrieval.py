"""Top-k candidate retrieval, explicit applicability rules and extractive, grounded responses."""

import hashlib
import json
import math
import re
import tomllib
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

import numpy as np
from pydantic import BeforeValidator, Field

from .contracts import Strict

CORPUS = Path(__file__).with_name("kb") / "sop-seed.md"
POLICY_PATH = CORPUS.with_suffix(".policy.toml")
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


# Trusted patterns are compiled on load. No retrieved text becomes a regex.
def _compile(value: object) -> re.Pattern[str]:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Expected a nonempty pattern")
    try:
        expr = re.compile(value, re.I)
    except re.error as exc:
        raise ValueError("Invalid SOP pattern") from exc
    if expr.search(""):
        raise ValueError("SOP pattern matches empty input")
    return expr


Expression = Annotated[re.Pattern[str], BeforeValidator(_compile)]


class Attempt(Strict):
    exclude: Expression
    require: list[Expression] = Field(min_length=1)
    notice: str = Field(min_length=1)

    def completed(self, text: str) -> bool:
        return not self.exclude.search(text) and all(p.search(text) for p in self.require)


class Rule(Strict):
    context: Expression
    symptom: Expression
    stop: Expression
    direction: Expression | None = None
    exclude: Expression | None = None
    unless: Expression | None = None
    negated_stop: Expression | None = None
    attempt: str | None = None

    def without_negated_stop(self, text: str) -> str:
        return self.negated_stop.sub("", text) if self.negated_stop else text


class Policy(Strict):
    version: str = Field(pattern=r"^1\.\d+\.\d+$")
    out_of_scope: Expression
    rules: dict[str, Rule]
    attempts: dict[str, Attempt] = Field(default_factory=dict)


def _load_policy(path: Path, articles: dict[str, Article]) -> tuple[Policy, str]:
    raw = path.read_bytes()
    policy = Policy.model_validate(tomllib.loads(raw.decode("utf8")))
    if policy.rules.keys() != articles.keys():
        raise ValueError("Policy and corpus must cover exactly the same SOP references")
    for key, rule in policy.rules.items():
        if rule.attempt is not None and rule.attempt not in policy.attempts:
            raise ValueError(f"{key} references an unknown attempt check")
        if rule.unless and not rule.exclude:
            raise ValueError(f"{key} has an exception without an exclusion")
    return policy, hashlib.sha256(raw).hexdigest()


@lru_cache(maxsize=1)
def _default_policy() -> Policy:
    # Preserve the module-level helpers for callers without a Knowledge instance.
    return _load_policy(POLICY_PATH, load_articles(CORPUS.read_text(encoding="utf8")))[0]


def applicable(a: Article, query: str, policy: Policy | None = None) -> bool:
    policy = policy or _default_policy()
    rule = policy.rules.get(a.key)
    if not rule or not codes(query) <= codes(a.text) or policy.out_of_scope.search(query):
        return False
    if rule.exclude and rule.exclude.search(query):
        if not rule.unless or not rule.unless.search(query):
            return False
    return bool(
        rule.context.search(query)
        and rule.symptom.search(query)
        and (not rule.direction or rule.direction.search(query))
    )


def attempted_new_code(text: str) -> bool:
    policy = _default_policy()
    text = policy.rules["KB-01"].without_negated_stop(text)
    return policy.attempts["clock_and_code"].completed(text)


def stop_condition(key: str, text: str, policy: Policy | None = None) -> bool:
    rule = (policy or _default_policy()).rules[key]
    return bool(rule.stop.search(rule.without_negated_stop(text)))


@dataclass(frozen=True)
class Guidance:
    outcome: str
    message: str
    citation: str | None = None


class Knowledge:
    def __init__(
        self,
        source: Path = CORPUS,
        vector_path: Path | None = None,
        *,
        policy_path: Path | None = None,
    ):
        raw = source.read_bytes()
        self.version = hashlib.sha256(raw).hexdigest()
        self.kb = load_articles(raw.decode("utf8"))
        metadata = policy_path or source.with_suffix(".policy.toml")
        self.policy: Policy | None = None
        self.policy_version: str | None = None
        self.policy_sha256: str | None = None
        # Custom ranking fixtures without a policy may retrieve, but never authorize advice.
        if source == CORPUS or policy_path is not None or metadata.exists():
            self.policy, self.policy_sha256 = _load_policy(metadata, self.kb)
            self.policy_version = self.policy.version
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
        if (
            method == "fallback"
            and self.policy
            and not any(applicable(self.kb[h["key"]], query, self.policy) for h in hits)
        ):
            return self.retrieve(query, "dense")
        return hits

    def ground(self, raw: str, hits: list[dict]) -> Guidance:
        # Re-resolve keys against the trusted corpus. Ignore all external prose and model citations.
        policy = self.policy
        if policy is None:
            return Guidance("insufficient", "此手册缺少适用性规则，请联系 IT 支持。")
        matches = [
            self.kb[h["key"]]
            for h in hits
            if h.get("key") in self.kb and applicable(self.kb[h["key"]], raw, policy)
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
        if stop_condition(a.key, raw, policy):
            return Guidance("stop", prefix + a.stop + "请暂停操作并联系 IT 支持。", a.key)
        rule = policy.rules[a.key]
        check = rule.attempt
        if check and policy.attempts[check].completed(rule.without_negated_stop(raw)):
            return Guidance(
                "advice",
                prefix + policy.attempts[check].notice + a.report + "请勿提供验证码。",
                a.key,
            )
        return Guidance(
            "advice", prefix + a.step + a.stop + a.report + "请勿提供口令和验证码。", a.key
        )
