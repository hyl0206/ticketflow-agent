"""LangGraph holds minimal memory. Request-local Turn owns credentials, facts and I/O."""

import asyncio
import hashlib
import json
import os
import time
from collections import deque
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import aiosqlite
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt

from .answers import Reply, remember, render, say
from .approvals import Entry, Ledger
from .client import Failure, TicketFlow
from .config import Settings
from .contracts import Draft, History, Lookup, Overdue, Read, SearchSop, tool_name
from .creation import assess, deliver, preview, result, revise
from .dialog import Facts, Finish, Intent, Memory, parse, plan, topic_of
from .hybrid import bind_topic, clarify_request, next_required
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
        if not i.lookup:
            raise Failure("denied", "UNREQUESTED_LOOKUP")
        if (call.page or 1) != (1 if i.number else i.page):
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
        if not isinstance(call, History) or call.mode == i.history:
            return
    raise Failure("denied", "UNBOUND_TARGET")


@dataclass
class Turn:
    client: TicketFlow
    planner: Planner
    text: str
    kb: Knowledge
    ledger: Ledger
    thread: str
    entry: Entry | None = None
    edited: Draft | None = None
    decision: str | None = None
    retry: bool = False
    intent: Intent = field(init=False)
    facts: Facts = field(default_factory=Facts)
    transcript: Conversation = field(default_factory=Conversation)
    queue: deque[Decision] = field(default_factory=deque)
    call: Read | None = None
    finish: Finish | None = None
    error: Failure | None = None
    response: Reply | None = None
    clarification: str | None = None

    @property
    def trace(self):
        return self.client.trace

    @property
    def settings(self):
        return self.client.settings

    async def decide(self, state: Memory):
        i = self.intent
        hybrid = self.settings.strategy == "hybrid"
        if hybrid and i.create:
            self.clarification = clarify_request(i)
            if self.clarification:
                # A question about a known ticket may still have a useful factual
                # answer, but must never navigate to a draft or a broad search.
                if i.target and not (i.ambiguous or i.invalid) and not self.edited:
                    if not self.facts.detail:
                        self.trace.routing.append("check_existing")
                        return Lookup(mode="detail", ticket_id=i.target)
                    if self.facts.detail["status"] != "CLOSED":
                        self.clarification = None
                self.trace.routing.append("clarify_intent")
                return Finish(action="clarify")
        if i.direct:
            self.trace.routing.append("direct")
            options = plan(i, self.facts)
            return options[0] if options else Finish(action="answer")
        if hybrid:
            required = next_required(i, self.facts)
            if required is not None:
                self.trace.routing.append("required")
                return required
        frame = Frame(
            i,
            self.facts,
            state.get("candidates", []),
            self.transcript,
            self.trace,
            extract_topic=hybrid and i.create,
        )
        async with asyncio.timeout(self.settings.model_timeout):
            if self.settings.strategy == "single":
                if not self.queue:
                    if self.trace.model_calls:
                        return Finish(action="answer")
                    self.queue.extend(await self.planner.batch(frame))
                return self.queue.popleft() if self.queue else Finish(action="answer")
            self.trace.routing.append("planner")
            action = await self.planner.decide(frame)
            if hybrid and i.create:
                # Only unresolved subjects reach the planner on this route.
                if not bind_topic(i, action):
                    self.clarification = "请明确故障对象，或用“关键词：设备名称”指定查重范围。"
                    return Finish(action="clarify")
                self.trace.routing.append("extract_topic")
            return action

    async def read(self, call: Read):
        f = self.facts
        # A null page and page 1 refer to the same Java read.
        if isinstance(call, Lookup) and call.mode == "find" and call.page is None:
            call = call.model_copy(update={"page": 1})
        if call in f.calls:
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
    if t.edited:
        t.intent.create = True
        t.intent.target = state.get("selected")
        t.intent.priority = t.edited.priority
        t.intent.keyword = topic_of(t.edited.title) or state.get("topic")
        t.intent.advice = False
        t.intent.text_only = False
        t.intent.listing = False
        t.intent.history = None
        t.intent.lookup = True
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
    t = runtime.context
    if t.call is not None:
        return "read"
    if (
        not t.error
        and t.finish
        and t.finish.action == "draft"
        and (t.intent.create or t.intent.text_only)
    ):
        return "prepare"
    return "reply"


async def read(state: Memory, runtime: Runtime[Turn]):
    t = runtime.context
    t.trace.nodes.append("read")
    try:
        if not t.call:
            raise Failure("invalid")
        await t.read(t.call)
    except Failure as exc:
        t.error = exc
    return {}


def reply(state: Memory, runtime: Runtime[Turn]):
    t = runtime.context
    t.trace.nodes.append("reply")
    if t.clarification and not t.error:
        t.response = say("clarify", t.clarification)
    else:
        t.response = render(t.intent, t.facts, t.finish, t.error)
    return remember(t.intent, t.facts, t.response, state)


def prepare(state: Memory, runtime: Runtime[Turn]):
    t = runtime.context
    t.trace.nodes.append("prepare")
    if not t.finish or t.finish.action != "draft":
        raise Failure("invalid")
    t.response = assess(t.intent, t.facts, t.finish, t.client.actor.may_create, t.edited)
    memory = remember(t.intent, t.facts, t.response, state)
    if t.response.outcome == "pending":
        if "extract_topic" in t.trace.routing:
            t.response = t.response.model_copy(
                update={
                    "answer": f"本次按标题关键词「{t.intent.keyword}」查重。" + t.response.answer
                }
            )
        try:
            t.entry = t.ledger.prepare(
                t.thread, t.client.actor.id, state["seq"], Draft.model_validate(t.response.draft)
            )
            t.response = preview(t.response, t.entry)
            memory.update(pending=t.entry.id, revision=t.entry.revision)
        except Failure as exc:
            t.response = say(exc.outcome, exc.explain())
    return memory


def review(state: Memory, runtime: Runtime[Turn]):
    # This node is restarted on resume. No DB or HTTP side effects before interrupt.
    t = runtime.context
    t.trace.nodes.append("review")
    choice = interrupt({"kind": "review", "revision": state["revision"]})
    if (
        not t.entry
        or t.entry.id != state["pending"]
        or t.thread != t.entry.thread
        or choice != t.decision
    ):
        raise Failure("denied")
    if choice != "approve":
        t.entry = t.ledger.discard(t.entry, choice)
        t.response = result(t.entry)
        return {"pending": None}
    return {}


async def execute(state: Memory, runtime: Runtime[Turn]):
    t = runtime.context
    t.trace.nodes.append("execute")
    if not t.entry or t.decision != "approve":
        raise Failure("denied")
    t.response, t.entry = await deliver(t.client, t.ledger, t.entry, recover=False)
    t.retry = t.response is None
    return {"pending": t.entry.id if t.retry else None}


async def recover(state: Memory, runtime: Runtime[Turn]):
    t = runtime.context
    t.trace.nodes.append("recover")
    if t.decision != "approve" or not t.entry or t.entry.state != "EXECUTING":
        raise Failure("denied")
    await asyncio.sleep(t.settings.recovery_backoff)
    try:
        current = await t.client.authenticate()
        if current.id != t.entry.owner or not current.may_create:
            raise Failure("denied")
    except Failure:
        t.entry = t.ledger.settle(t.entry, "unknown")
        t.response = result(t.entry)
        return {"pending": None}
    t.response, t.entry = await deliver(t.client, t.ledger, t.entry, recover=True)
    return {"pending": None}


def start_route(state: Memory, runtime: Runtime[Turn]):
    return "recover" if runtime.context.retry else "begin"


def after_prepare(state: Memory):
    return "review" if state.get("pending") else END


def after_review(state: Memory, runtime: Runtime[Turn]):
    return "execute" if runtime.context.decision == "approve" else END


def after_execute(state: Memory, runtime: Runtime[Turn]):
    return "recover" if runtime.context.retry else END


def compile_graph(checkpointer):
    # ty does not recognize LangGraph's structural TypedDict protocol (PEP 589).
    graph = StateGraph(Memory, context_schema=Turn)  # ty: ignore[invalid-argument-type]
    for node in (begin, decide, read, reply, prepare, review, execute, recover):
        graph.add_node(node.__name__, node)
    graph.add_conditional_edges(START, start_route, ["begin", "recover"])
    graph.add_edge("begin", "decide")
    graph.add_conditional_edges("decide", route, ["read", "reply", "prepare"])
    graph.add_edge("read", "decide")
    graph.add_edge("reply", END)
    graph.add_conditional_edges("prepare", after_prepare, ["review", END])
    graph.add_conditional_edges("review", after_review, ["execute", END])
    graph.add_conditional_edges("execute", after_execute, ["recover", END])
    graph.add_edge("recover", END)
    return graph.compile(checkpointer=checkpointer)


def graph_config(thread: str):
    return {"configurable": {"thread_id": thread}, "recursion_limit": 24}


class Engine:
    """Single worker. The lock stripe bounds memory even under many unknown session IDs."""

    def __init__(
        self,
        settings: Settings,
        graph,
        planner: Planner,
        observer: Callable | None = None,
        clock=time.time,
    ):
        self.settings, self.graph, self.planner = settings, graph, planner
        self.observer = observer
        self.ledger = Ledger(settings.data_dir / "actions.sqlite", clock)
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

    def new_turn(self, client: TicketFlow, thread: str, text: str = ""):
        return Turn(client, self.planner, text, self.kb, self.ledger, thread)

    async def _resume(self, t: Turn, entry: Entry, action: str) -> Reply:
        t.entry, t.decision = entry, action
        config = graph_config(t.thread)
        if entry.state == "EXECUTING":
            if action != "approve":
                return say("unknown", "操作可能已提交，无法撤回，请先核实。")
            t.retry = True
            await self.graph.ainvoke({}, config, context=t, durability="sync")
        elif entry.state == "PENDING":
            snapshot = await self.graph.aget_state(config)
            if snapshot.values.get("pending") != entry.id or "review" not in snapshot.next:
                return result(self.ledger.discard(entry, "invalidated"))
            await self.graph.ainvoke(Command(resume=action), config, context=t, durability="sync")
        else:
            return result(entry)
        if t.response is None:
            raise Failure("unknown")
        return t.response

    async def message(self, client: TicketFlow, sid: str, text: str) -> Reply:
        thread = thread_for(client.actor.id, sid)
        t = self.new_turn(client, thread, text)
        try:
            async with asyncio.timeout(self.settings.turn_timeout), self.lock(thread):
                old = self.ledger.active(thread)
                if old and old.state == "PENDING":
                    # Natural language can invalidate but can never approve a request.
                    if old.expires > self.ledger.clock():
                        t.edited = revise(text, old.snapshot())
                    await self._resume(self.new_turn(client, thread), old, "invalidated")
                if old and old.state in {"EXECUTING", "UNKNOWN"} and parse(text, {}).create:
                    return say("unknown", "原请求待核实，无法换键提交，请先核实原单。")
                await self.graph.ainvoke({}, graph_config(thread), context=t, durability="sync")
        except TimeoutError:
            return say("unavailable", "本次查询超时，结果未核实。")
        if t.response is None:
            raise Failure("unknown")
        return t.response

    async def decision(self, client: TicketFlow, opaque: str, choice: str) -> Reply:
        entry = self.ledger.owned(opaque, client.actor.id)
        async with self.lock(entry.thread):
            entry = self.ledger.owned(opaque, client.actor.id)
            if not client.actor.may_create:
                if entry.state == "PENDING":
                    self.ledger.discard(entry, "denied")
                raise Failure("denied")
            if entry.state == "PENDING" and entry.expires <= self.ledger.clock():
                choice = "expired"
            elif choice == "cancel":
                choice = "cancelled"
            t = self.new_turn(client, entry.thread)
            return await self._resume(t, entry, choice)


@asynccontextmanager
async def engine(
    settings: Settings, planner: Planner | None = None, observer=None, clock=time.time
):
    settings.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    real = None
    if planner is None:
        if settings.model_mode == "openai":
            real = GPT.from_environment(settings)
            planner = real
        else:
            planner = Offline()
    try:
        path = settings.data_dir / "memory.sqlite"
        path.touch(mode=0o600, exist_ok=True)
        async with aiosqlite.connect(path) as conn:
            saver = AsyncSqliteSaver(conn)
            await saver.setup()
            yield Engine(settings, compile_graph(saver), planner, observer, clock)
    finally:
        if real:
            await real.client.close()
