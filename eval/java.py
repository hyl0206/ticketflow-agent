"""Real isolated D20 services. Explicit fault injection happens below the application HTTP client."""

import json

import httpx

from scripts.lab import Lab, check
from ticketflow_agent.sandbox import SimulatedCrash, response
from ticketflow_agent.telemetry import digest

from .data import NUMBERS, TICKETS, Fixture


class TestProxy(httpx.AsyncBaseTransport):
    def __init__(self, env):
        self.env = env
        self.upstream = httpx.AsyncHTTPTransport(trust_env=False, retries=0)

    async def aclose(self):
        await self.upstream.aclose()

    async def handle_async_request(self, request):
        e = self.env
        fault = e.fault
        path = request.url.path
        create = path == "/api/tickets" and request.method == "POST"
        if create:
            key = request.headers["Idempotency-Key"]
            body = json.loads(request.content)
            alias = next(
                a
                for a, account in e.lab.accounts.items()
                if account.headers()["Authorization"] == request.headers["Authorization"]
            )
            e.posts.append({"key_hash": digest(key), "payload": body, "owner": e.users[alias]})
            if fault == "mismatch":
                # An independent setup transaction seeds a same-key, different-body reservation.
                setup = e.lab.http.post(
                    "/api/tickets",
                    headers={**e.headers(alias), "Idempotency-Key": key},
                    json={
                        "title": "预置其他内容",
                        "description": "合成冲突样本",
                        "priority": "LOW",
                    },
                )
                check(setup.status_code == 201, "Could not seed an isolated mismatch")
                existing = setup.json()["data"]["id"]
                e.baseline.add(existing)
                e.observed.append(
                    {"source": "fixture_setup", "status": 201, "excluded_ticket": existing}
                )
        if fault == "expired_jwt" and path == "/api/auth/me":
            return e.inject(401, "UNAUTHENTICATED")
        if fault == "summary_busy" and path.endswith("/reopen-summary"):
            return e.inject(503, "SUMMARY_BUSY")
        if create and fault == "pending_once" and len(e.posts) == 1:
            return e.inject(409, "IDEMPOTENCY_IN_PROGRESS")
        if create and fault == "rate_limited":
            return e.inject(429, "RATE_LIMITED", {"Retry-After": "8"})
        result = await self.upstream.handle_async_request(request)
        seen = {
            "source": "java",
            "method": request.method,
            "trace_id": result.headers.get("X-Trace-Id"),
            "status": result.status_code,
        }
        e.observed.append(seen)
        if fault == "read_timeout" and path == f"/api/tickets/{e.ids[105]}":
            await result.aread()
            await result.aclose()
            seen["injected"] = "read_timeout"
            raise httpx.ReadTimeout("injected detail timeout")
        if create:
            await result.aread()
            if result.status_code in (200, 201):
                seen.update(
                    {
                        "id": result.json()["data"]["id"],
                        "replayed": result.headers["Idempotency-Replayed"],
                    }
                )
            if (
                fault == "both_lost"
                or fault in {"lost_response", "window_elapsed"}
                and len(e.posts) == 1
            ):
                check(result.status_code in {200, 201}, "Cannot discard unsuccessful Java response")
                await result.aclose()
                seen["injected"] = "discard_success"
                if fault == "window_elapsed":
                    raise SimulatedCrash("interrupted after Java commit")
                raise httpx.ReadTimeout("response loss after commit")
        return result


class RealFixture(Fixture):
    label = "D20 isolated Compose + test proxy"

    def __init__(self, fault: str, lab: Lab):
        self.fault, self.lab = fault, lab
        # New registrations, real Java-generated ticket IDs, real transitions for every case.
        lab.seed()
        self.ids = {k: lab.id(k) for k in TICKETS}
        self.numbers = {k: lab.number(k) for k in NUMBERS}
        self.users = {k: x.id for k, x in lab.accounts.items()}
        self.baseline = set(self.ids.values())
        self.sent = []
        self.observed = []
        # Align the synthetic REOPEN reference while retaining the actual operation order.
        lab.sql(f"""UPDATE ticket_operation_log SET created_at=CASE operation_type
            WHEN 'CREATE' THEN '2026-10-19 10:00:00' WHEN 'ASSIGN' THEN '2026-10-19 11:00:00'
            WHEN 'STATUS_CHANGE' THEN '2026-10-19 12:00:00' WHEN 'REOPEN' THEN '2026-10-20 08:30:00'
            WHEN 'RESOLVE' THEN IF(id=(SELECT low FROM (SELECT MIN(id) low FROM ticket_operation_log
                WHERE ticket_id={self.ids[101]} AND operation_type='RESOLVE') a),
                '2026-10-19 17:00:00','2026-10-20 09:30:00')
            ELSE created_at END WHERE ticket_id={self.ids[101]};""")

    def inject(self, status, code, headers=None):
        r = response(None, status, code, headers)
        self.observed.append(
            {
                "source": "injected",
                "status": status,
                "code": code,
                "trace_id": r.headers["X-Trace-Id"],
            }
        )
        return r

    @property
    def url(self):
        return self.lab.url

    @property
    def transport(self):
        return TestProxy(self)

    def headers(self, alias):
        return self.lab.accounts[alias].headers()

    @property
    def posts(self):
        return self.sent

    def revoke(self):
        self.lab.roles("A", ["AGENT"])

    def inspect(self):
        # Scope every observation to this case's fresh principals. No foreign rows are counted.
        owners = ",".join(str(i) for i in self.users.values())
        excluded = ",".join(str(i) for i in sorted(self.baseline))
        rows = self.lab.sql(f"""SELECT id,ticket_no,creator_id,priority,
           (SELECT COUNT(*) FROM ticket_operation_log l WHERE l.ticket_id=t.id AND operation_type='CREATE'),
           (SELECT COUNT(*) FROM ticket_outbox o WHERE o.ticket_id=t.id AND event_type='TICKET_CREATED'),
           (SELECT COUNT(*) FROM ticket_creation x WHERE x.ticket_id=t.id AND operation='CREATE_TICKET')
           FROM ticket t WHERE creator_id IN ({owners}) AND id NOT IN ({excluded});""")
        stored = []
        events = []
        audits = 0
        reserved = 0
        for line in rows.splitlines():
            i, no, owner, priority, nlog, nev, nkey = line.split()
            stored.append(
                {"id": int(i), "ticketNo": no, "creatorId": int(owner), "priority": priority}
            )
            events.extend([int(i)] * int(nev))
            audits += int(nlog)
            reserved += int(nkey)
        return {
            "ids": [t["id"] for t in stored],
            "commits": len(stored),
            "stored": stored,
            "audits": audits,
            "events": len(events),
            "event_ids": events,
            "reservations": reserved,
            "proxy": self.observed,
        }
