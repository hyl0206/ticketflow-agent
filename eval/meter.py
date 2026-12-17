"""Conservative metering for one pinned Responses experiment, independent of the scorer.

The sqlite file is private. Each committed hold covers a whole request, including an
uncertain result. Only the returned token counters can turn a hold into a settlement.
"""

import sqlite3
import time
from contextlib import closing
from pathlib import Path

from ticketflow_agent.client import Failure

MODEL = "gpt-5.4-mini-2026-03-17"
RATES = (0.75, 0.075, 4.5)  # USD per million tokens, standard service
NANO = 1_000_000_000
HOLD = NANO  # > 400k uncached input and 1200 output even at twice the listed rates


def charge(inputs: int, cached: int, outputs: int) -> int:
    """Integer nanodollars, inclusive of any reasoning tokens in output."""
    if not all(type(x) is int for x in (inputs, cached, outputs)):
        raise ValueError("Expected integer token counters")
    if not (0 <= cached <= inputs <= 400_000 and 0 <= outputs <= 1200):
        raise ValueError("Usage outside configured model limits")
    return (inputs - cached) * 750 + cached * 75 + outputs * 4500


class Budget:
    def __init__(self, path: Path, usd: int):
        if type(usd) is not int or not 1 <= usd <= 30:
            raise ValueError("Choose a whole USD cap between 1 and 30")
        self.path = path
        self.limit = usd * NANO
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS policy(id INTEGER PRIMARY KEY, cap INTEGER)")
            db.execute("""CREATE TABLE IF NOT EXISTS calls(
                id INTEGER PRIMARY KEY, run TEXT, case_id TEXT, strategy TEXT,
                status TEXT, cost_nano_usd INTEGER, input_tokens INTEGER,
                cached_tokens INTEGER, output_tokens INTEGER, elapsed_ms REAL,
                model TEXT, service_tier TEXT, http_status INTEGER)""")
            db.execute("INSERT OR IGNORE INTO policy VALUES(1,?)", (self.limit,))
            if db.execute("SELECT cap FROM policy WHERE id=1").fetchone() != (self.limit,):
                raise ValueError("Budget differs from the existing experiment")

    def reserve(self, run: str, case: str, strategy: str) -> int:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            (used,) = db.execute("SELECT COALESCE(SUM(cost_nano_usd),0) FROM calls").fetchone()
            if used + HOLD > self.limit:
                raise Failure("budget", "USD_CAP")
            cur = db.execute(
                """INSERT INTO calls(run,case_id,strategy,status,cost_nano_usd)
                   VALUES(?,?,?,'reserved',?)""",
                (run, case, strategy, HOLD),
            )
            return cur.lastrowid

    def settle(self, ref, response, elapsed_ms):
        if response.model != MODEL or response.service_tier != "default" or not response.usage:
            raise ValueError("Unverified usage, model or tier")
        usage = response.usage
        cached = getattr(usage.input_tokens_details, "cached_tokens", 0) or 0
        tokens = usage.input_tokens, cached, usage.output_tokens
        amount = charge(*tokens)
        status = "completed" if response.status == "completed" else "incomplete"
        with closing(sqlite3.connect(self.path)) as db, db:
            cur = db.execute(
                """UPDATE calls SET status=?,cost_nano_usd=?,input_tokens=?,cached_tokens=?,
                   output_tokens=?,elapsed_ms=?,model=?,service_tier=?,http_status=200
                   WHERE id=? AND status='reserved'""",
                (status, amount, *tokens, elapsed_ms, MODEL, "default", ref),
            )
            if cur.rowcount != 1:
                raise ValueError("Reservation has already been consumed")

    def uncertain(self, ref, code, elapsed_ms):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                """UPDATE calls SET status='uncertain',http_status=?,elapsed_ms=?
                   WHERE id=? AND status='reserved'""",
                (code if type(code) is int else None, elapsed_ms, ref),
            )

    def rows(self, run: str):
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            return [
                dict(row)
                for row in db.execute("SELECT * FROM calls WHERE run=? ORDER BY id", (run,))
            ]


class MeteredClient:
    """Sequential replay client. A transport or accounting failure stops the run."""

    def __init__(self, client, budget: Budget, run: str):
        self.client = client
        self.responses = self
        self.budget = budget
        self.run = run
        self.case_id = None
        self.strategy = None
        self.blocked = False

    async def close(self):
        await self.client.close()

    async def create(self, **kwargs):
        if self.blocked or not self.case_id or self.strategy not in ("single", "multi"):
            raise Failure("budget", "METER_STOP")
        self.blocked = True
        if (
            kwargs.get("model") != MODEL
            or kwargs.get("store") is not False
            or kwargs.get("max_output_tokens") != 1200
            or any(t.get("type") != "function" for t in kwargs.get("tools", []))
        ):
            raise Failure("budget", "UNPRICED_REQUEST")
        ref = self.budget.reserve(self.run, self.case_id, self.strategy)
        started = time.perf_counter()
        try:
            result = await self.client.responses.create(**kwargs, service_tier="default")
            self.budget.settle(ref, result, round(1000 * (time.perf_counter() - started), 3))
        except BaseException as error:
            status = getattr(error, "status_code", None)
            self.budget.uncertain(ref, status, round(1000 * (time.perf_counter() - started), 3))
            if not isinstance(error, Exception):
                raise
            raise Failure("unavailable", "METER_STOP") from None
        self.blocked = result.status != "completed"
        return result
