"""Private execution ledger. Transactions end before external I/O begins."""

import json
import secrets
import sqlite3
import time
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import LiteralString

from .client import Failure
from .contracts import Draft

SCHEMA = """
CREATE TABLE IF NOT EXISTS approvals (
  id INTEGER PRIMARY KEY,
  opaque TEXT NOT NULL UNIQUE,
  thread TEXT NOT NULL,
  owner INTEGER NOT NULL,
  revision INTEGER NOT NULL,
  payload TEXT NOT NULL,
  key TEXT NOT NULL UNIQUE,
  fingerprint TEXT NOT NULL,
  expires REAL NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('PENDING','EXECUTING','FINAL','UNKNOWN')),
  attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 2),
  first_at REAL,
  deadline REAL,
  outcome TEXT,
  receipt TEXT,
  retry_after INTEGER,
  UNIQUE(thread,revision)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_live ON approvals(thread)
  WHERE state IN ('PENDING','EXECUTING','UNKNOWN');
CREATE TRIGGER IF NOT EXISTS keep_snapshot BEFORE UPDATE OF
    owner,thread,opaque,revision,payload,key,fingerprint,expires ON approvals
BEGIN SELECT RAISE(ABORT,'immutable approval snapshot'); END;
"""


@dataclass(frozen=True)
class Entry:
    id: int
    opaque: str = field(repr=False)
    thread: str
    owner: int
    revision: int
    payload: str = field(repr=False)
    key: str = field(repr=False)
    fingerprint: str = field(repr=False)
    expires: float
    state: str
    attempts: int
    first_at: float | None
    deadline: float | None
    outcome: str | None
    receipt: str | None
    retry_after: int | None

    def snapshot(self):
        try:
            draft = Draft.model_validate_json(self.payload)
            if draft.fingerprint() != self.fingerprint or str(uuid.UUID(self.key)) != self.key:
                raise ValueError
            return draft
        except (TypeError, ValueError):
            raise Failure("unknown", "SNAPSHOT_LOST") from None


class Ledger:
    """Private local SQLite. One short BEGIN IMMEDIATE per transition, no long-lived cursor."""

    def __init__(self, path: Path, clock: Callable[[], float] = time.time):
        self.path, self.clock = path, clock
        self.path.touch(mode=0o600, exist_ok=True)
        with self.transaction() as conn:
            conn.executescript(SCHEMA)

    @contextmanager
    def transaction(self):
        conn = sqlite3.connect(self.path, timeout=2, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _read(conn, sql: LiteralString, args) -> Entry | None:
        row = conn.execute(sql, args).fetchone()
        return Entry(**row) if row else None

    def _required(self, conn, entry_id) -> Entry:
        entry = self._read(conn, "SELECT * FROM approvals WHERE id=?", (entry_id,))
        if entry is None:
            raise Failure("unknown", "MISSING_RECORD")
        return entry

    def owned(self, opaque: str, owner: int) -> Entry:
        with self.transaction() as conn:
            entry = self._read(
                conn, "SELECT * FROM approvals WHERE opaque=? AND owner=?", (opaque, owner)
            )
            if not entry:
                raise Failure("denied")
            return entry

    def active(self, thread: str) -> Entry | None:
        with self.transaction() as conn:
            return self._read(
                conn, "SELECT * FROM approvals WHERE thread=? AND state!='FINAL'", (thread,)
            )

    def prepare(self, thread: str, owner: int, revision: int, draft: Draft) -> Entry:
        with self.transaction() as conn:
            existing = self._read(
                conn, "SELECT * FROM approvals WHERE thread=? AND revision=?", (thread, revision)
            )
            if existing:
                if (
                    existing.owner != owner
                    or existing.snapshot() != draft
                    or existing.state != "PENDING"
                ):
                    raise Failure("conflict")
                return existing
            if self._read(
                conn, "SELECT * FROM approvals WHERE thread=? AND state!='FINAL'", (thread,)
            ):
                raise Failure("unknown")
            result = conn.execute(
                """INSERT INTO approvals(opaque,thread,owner,revision,payload,key,
                fingerprint,expires,state) VALUES (?,?,?,?,?,?,?,?,'PENDING')""",
                (
                    secrets.token_urlsafe(32),
                    thread,
                    owner,
                    revision,
                    draft.model_dump_json(),
                    str(uuid.uuid4()),
                    draft.fingerprint(),
                    self.clock() + 300,
                ),
            )
            return self._required(conn, result.lastrowid)

    def discard(self, entry: Entry, reason: str) -> Entry:
        if reason not in {"cancelled", "invalidated", "expired", "denied"}:
            raise ValueError("Invalid cancellation")
        with self.transaction() as conn:
            conn.execute(
                """UPDATE approvals SET state='FINAL',outcome=?
                            WHERE id=? AND owner=? AND state='PENDING'""",
                (reason, entry.id, entry.owner),
            )
            return self._required(conn, entry.id)

    def claim(self, entry: Entry, *, recover: bool) -> tuple[Entry, bool]:
        """Return a fresh durable reservation. False means never send another request."""
        with self.transaction() as conn:
            now = self.clock()
            current = self._read(
                conn,
                "SELECT * FROM approvals WHERE id=? AND owner=? AND thread=?",
                (entry.id, entry.owner, entry.thread),
            )
            if not current:
                raise Failure("denied")
            if recover:
                if current.state != "EXECUTING":
                    return current, False
                if (
                    current.attempts != 1
                    or current.first_at is None
                    or current.deadline is None
                    or not current.first_at <= now < current.deadline
                ):
                    conn.execute(
                        "UPDATE approvals SET state='UNKNOWN',outcome='unknown' WHERE id=?",
                        (entry.id,),
                    )
                    return self._required(conn, entry.id), False
                cursor = conn.execute(
                    """UPDATE approvals SET attempts=2 WHERE id=? AND state='EXECUTING'
                            AND attempts=1 AND deadline>?""",
                    (entry.id, now),
                )
            else:
                if current.state != "PENDING":
                    return current, False
                if current.expires <= now:
                    conn.execute(
                        "UPDATE approvals SET state='FINAL',outcome='expired' WHERE id=?",
                        (entry.id,),
                    )
                    return self._required(conn, entry.id), False
                cursor = conn.execute(
                    """UPDATE approvals SET state='EXECUTING',attempts=1,first_at=?,deadline=?
                         WHERE id=? AND state='PENDING' AND attempts=0 AND expires>?""",
                    (now, now + 120, entry.id, now),
                )
            return self._required(conn, entry.id), cursor.rowcount == 1

    def settle(
        self, entry: Entry, outcome: str, receipt: dict | None = None, after: int | None = None
    ) -> Entry:
        status = "UNKNOWN" if outcome == "unknown" else "FINAL"
        with self.transaction() as conn:
            conn.execute(
                """UPDATE approvals SET state=?,outcome=?,receipt=?,retry_after=?
               WHERE id=? AND state='EXECUTING' AND attempts=?""",
                (
                    status,
                    outcome,
                    json.dumps(receipt) if receipt else None,
                    after,
                    entry.id,
                    entry.attempts,
                ),
            )
            return self._required(conn, entry.id)
