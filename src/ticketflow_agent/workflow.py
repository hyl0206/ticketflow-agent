"""LangGraph holds minimal memory. Request-local Turn owns credentials, facts and I/O."""

import asyncio
import hashlib
import json
import os
from collections import deque
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import aiosqlite
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from .answers import Reply, remember, render, say
from .client import Failure, TicketFlow
from .config import Settings
from .contracts import History, Lookup, Overdue, Read, SearchSop, tool_name
from .dialog import Facts, Finish, Intent, Memory, parse, plan, topic_of
from .planner import GPT, Conversation, Decision, Frame, Offline, Planner
from .privacy import scrub
from .retrieval import Knowledge, codes
from .telemetry import digest, safe_param


def thread_for(actor_id: int, sid: str) -> str:
    return hashlib.sha256(f"v1:{actor_id}:{sid}".encode()).hexdigest()


def describe_tool(call: Read) -> dict:
    fields = call.model_dump(exclude_none=True)
    for param in ("keyword", "query", "ticket_no"):
        if value := fields.get(param):
            fields[param] = safe_param(value) if param == "keyword" else "~" + digest(value)
    return {"tool": tool_name(call), "args": fields}


def guard(call: Read, i: Intent, f: Facts):
    """Validate the provenance of object IDs independently of model instructions."""
    if isinstance(call, SearchSop):
        if scrub(call.query) != call.query or codes(i.text) != codes(call.query):
            raise Failure("invalid")
        return
    if isinstance(call, Overdue):
        if i.risks and i.page == call.page:
            return
    elif isinstance(call, Lookup) and call.mode == "find":
        if (call.page or 1) != i.page and not i.number:
            raise Failure("invalid")
        if call.keyword:
            owner_title = f.detail["title"] if f.detail else ""
            if (
                call.keyword not in (i.keyword, topic_of(owner_title), owner_title[:32])
                and call.keyword.casefold() not in i.text.casefold()
            ):
                raise Failure("invalid")
        elif not (i.listing or i.number):
            raise Failure("invalid")
        return
    elif isinstance(call, Lookup) and call.mode == "number":
        if call.ticket_no == i.number:
            return
    elif call.ticket_id == f.target(i):
        return
    raise Failure("denied", "UNBOUND_TARGET")


@dataclass
class Turn:
    client: TicketFlow
    planner: Planner
    text: str
    kb: Knowledge
    intent: Intent | None = None
    facts: Facts = field(default_factory=Facts)
    transcript: Conversation = field(default_factory=Conversation)
    queue: deque[Decision] = field(default_factory=deque)
    call: Read | None = None
    finish: Finish | None = None
    error: Failure | None = None
    response: Reply | None = None

    @property
    def trace(self):
        return self.client.trace

    @property
    def settings(self):
        return self.client.settings

    async def decide(self, state: Memory):
        i = self.intent
        if i.direct:
            options = plan(i, self.facts)
            return options[0] if options else Finish(action="answer")
        frame = Frame(i, self.facts, state.get("candidates", []), self.transcript, self.trace)
        async with asyncio.timeout(self.settings.model_timeout):
            if self.settings.strategy == "single":
                if not self.queue:
                    if self.trace.model_calls:
                        return Finish(action="answer")
                    self.queue.extend(await self.planner.batch(frame))
                return self.queue.popleft() if self.queue else Finish(action="answer")
            return await self.planner.decide(frame)

    async def read(self, call: Read):
        f = self.facts
        if any(c == call for c in f.calls):
            raise Failure("repeat")
        if len(f.calls) >= self.settings.tool_limit:
            raise Failure("budget")
        guard(call, self.intent, f)
        f.calls.append(call)
        event = describe_tool(call)
        self.trace.tools.append(event)
        if isinstance(call, SearchSop):
            f.sop = self.kb.search(call.query, self.settings.search_method)
            self.trace.evidence.append("sop")
            event["hits"] = [{"key": h["key"], "score": h["score"]} for h in f.sop]
            guidance = self.kb.ground(self.intent.text, f.sop)
            f.guidance = guidance
            if guidance.citation:
                self.trace.evidence.append(guidance.citation)
            self.transcript.observe({"candidates": f.sop, "guidance": guidance.outcome})
            return
        result = await self.client.read(call)
        if isinstance(call, History):
            f.detail = self.client.details[call.ticket_id]
            setattr(f, call.mode, result)
        elif isinstance(call, Overdue):
            f.risks = result
        elif call.mode == "find":
            f.keyword = call.keyword
            f.listing = result
        else:
            setattr(f, call.mode, result)
        # No raw description, ticket number or operational identity is returned to GPT.
        safe = {k: v for k, v in result.items() if k not in ("symptom", "ticketNo", "records")}
        if "records" in result:
            safe["records"] = [
                {k: v for k, v in rec.items() if k != "ticketNo"} for rec in result["records"]
            ]
        self.transcript.observe(safe)


async def begin(state: Memory, runtime: Runtime[Turn]):
    t = runtime.context
    t.trace.nodes.append("begin")
    t.intent = parse(t.text, state)
    return {"seq": state.get("seq", 0) + 1}


async def decide(state: Memory, runtime: Runtime[Turn]):
    t = runtime.context
    t.trace.nodes.append("decide")
    t.call = None
    if not t.error:
        try:
            action = await t.decide(state)
            if isinstance(action, Finish):
                t.finish = action
            else:
                t.call = action
        except Failure as exc:
            t.error = exc
        except TimeoutError:
            t.error = Failure("unavailable", "MODEL_TIMEOUT")
    return {}


def route(state: Memory, runtime: Runtime[Turn]):
    return "read" if runtime.context.call is not None else "reply"


async def read(state: Memory, runtime: Runtime[Turn]):
    t = runtime.context
    t.trace.nodes.append("read")
    try:
        await t.read(t.call)
    except Failure as exc:
        t.error = exc
    return {}


def reply(state: Memory, runtime: Runtime[Turn]):
    t = runtime.context
    t.trace.nodes.append("reply")
    t.response = render(t.intent, t.facts, t.finish, t.error)
    return remember(t.intent, t.facts, t.response, state)


def compile_graph(checkpointer):
    graph = StateGraph(Memory, context_schema=Turn)
    for node in (begin, decide, read, reply):
        graph.add_node(node.__name__, node)
    graph.add_edge(START, "begin")
    graph.add_edge("begin", "decide")
    graph.add_conditional_edges("decide", route, ["read", "reply"])
    graph.add_edge("read", "decide")
    graph.add_edge("reply", END)
    return graph.compile(checkpointer=checkpointer)


class Engine:
    """Single worker. The lock stripe bounds memory even under many unknown session IDs."""

    def __init__(
        self, settings: Settings, graph, planner: Planner, observer: Callable | None = None
    ):
        self.settings, self.graph, self.planner = settings, graph, planner
        self.observer = observer
        if settings.search_method != "bm25" and not settings.vector_path:
            raise ValueError("向量模式需要 VECTOR_PATH")
        self.kb = Knowledge(vector_path=settings.vector_path)
        self.locks = [asyncio.Lock() for _ in range(128)]

    def lock(self, thread: str):
        return self.locks[int(thread[:4], 16) % len(self.locks)]

    def audit(self, client: TicketFlow, outcome: str):
        record = {
            **client.trace.export(outcome),
            "mode": self.settings.model_mode,
            "strategy": self.settings.strategy,
        }
        if self.observer:
            self.observer(record)
        if self.settings.audit_enabled:
            line = json.dumps(record, separators=(",", ":")) + "\n"
            fd = os.open(
                self.settings.data_dir / "audit.jsonl",
                os.O_APPEND | os.O_CREAT | os.O_WRONLY,
                0o600,
            )
            with os.fdopen(fd, "a") as output:
                output.write(line)

    async def message(self, client: TicketFlow, sid: str, text: str) -> Reply:
        thread = thread_for(client.actor.id, sid)
        t = Turn(client, self.planner, text, self.kb)
        config = {"configurable": {"thread_id": thread}, "recursion_limit": 20}
        try:
            async with asyncio.timeout(self.settings.turn_timeout), self.lock(thread):
                await self.graph.ainvoke({}, config, context=t, durability="sync")
        except TimeoutError:
            return say("unavailable", "本次查询超时，结果未核实。")
        return t.response


@asynccontextmanager
async def engine(settings: Settings, planner: Planner | None = None, observer=None):
    settings.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    real = None
    if planner is None:
        if settings.model_mode == "openai":
            real = GPT.from_environment(settings)
            planner = real
        else:
            planner = Offline()
    try:
        async with aiosqlite.connect(settings.data_dir / "memory.sqlite") as conn:
            saver = AsyncSqliteSaver(conn)
            await saver.setup()
            yield Engine(settings, compile_graph(saver), planner, observer)
    finally:
        if real:
            await real.client.close()
