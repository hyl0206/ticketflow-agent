"""Private evaluation data, never imported by application code."""

import hashlib
import json
import re
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from ticketflow_agent.sandbox import IDS, Sandbox
from ticketflow_agent.telemetry import digest

CASES = Path(__file__).with_name("cases.jsonl")
SLOTS = re.compile(r"(?<![a-zA-Z0-9])(101|102|103|104|105|106|201|301)(?![a-zA-Z0-9])")
TICKETS = (101, 102, 103, 104, 105, 106, 201, 301)
NUMBERS = {101: "TK20261020ABCDEF", 201: "TK2026102011BEEF"}
CONTROLS = {"@confirm", "@cancel", "@double_confirm", "@old_confirm", "@other_user_confirm"}


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str
    split: str
    group: str
    actor: str
    turns: list[str]
    fixture: str
    requires: list[str]
    outcome: str
    sop: list[str]
    posts: int
    commits: int
    check: str


def dataset(path: Path = CASES):
    cases = [
        Case.model_validate_json(line) for line in path.read_text(encoding="utf8").splitlines()
    ]
    if len(cases) != len({c.id for c in cases}) or any(
        t.startswith("@") and t not in CONTROLS for c in cases for t in c.turns
    ):
        raise ValueError("Invalid dataset")
    return cases


class SimulatedTime:
    now = 1792576800.0  # 2026-10-21 10:00 UTC

    def __call__(self):
        return self.now


class Fixture:
    """Identity/ID mapping and independent observations of the synthetic backend."""

    label = "synthetic HTTP"

    def __init__(self, fault):
        self.service = Sandbox(fault)
        self.ids = {k: k for k in TICKETS}
        self.numbers = NUMBERS
        self.users = IDS
        self.fault = fault
        self.setup = []

    @property
    def transport(self):
        return self.service.transport

    def headers(self, alias):
        return {"Authorization": "Bearer demo-" + alias}

    def bind(self, text: str):
        # Exactly one pass on ID slots. Never rewrite E101, time or part of a ticket number.
        result = SLOTS.sub(lambda m: str(self.ids[int(m[1])]), text)
        return re.sub(
            r"TK[0-9]{8}[A-F0-9]{6}",
            lambda m: self.numbers[next(k for k, v in NUMBERS.items() if v == m[0])],
            result,
        )

    def normalize_op(self, op: str):
        kind, _, value = op.partition(":")
        if kind in {"detail", "history", "recent"}:
            mapped = {str(v): k for k, v in self.ids.items()}.get(value, "unmapped")
            return f"{kind}:{mapped}"
        if kind == "number":
            mapped = {digest(no): NUMBERS[alias] for alias, no in self.numbers.items()}.get(
                value, "unmapped"
            )
            return "number:" + mapped
        return op

    @property
    def posts(self):
        return self.service.posts

    def revoke(self):
        self.service.roles["A"] = ["AGENT"]

    def inspect(self):
        created = list(self.service.outbox)
        # Count persisted simulated tickets, operations and events independently of agent claims.
        tickets = {k: t for k, t in self.service.tickets.items() if k not in TICKETS}
        return {
            "ids": list(tickets),
            "commits": len(tickets),
            "audits": sum(self.service.operations[k].count("CREATE") for k in tickets),
            "events": len(created),
            "event_ids": created,
            "stored": [
                {k: t[k] for k in ("id", "ticketNo", "creatorId", "priority")}
                for t in tickets.values()
            ],
        }

    @property
    def url(self):
        return "http://127.0.0.1:18080"


def file_hash(path: Path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def dump_json(path: Path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
