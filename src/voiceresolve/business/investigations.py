"""Stream bounded, tenant-scoped specialist reads and their verified result."""

import asyncio
from contextlib import contextmanager
import json
from threading import Event

from ..config import Settings
from .service import BusinessError
from .specialists import SpecialistWorkflow
from .tools import BusinessTools


class InvestigationTools(BusinessTools):
    @contextmanager
    def authenticated(self):
        with super().authenticated() as repo:
            repo.settings()
            yield repo


class InvestigationWorkflow(SpecialistWorkflow):
    def __init__(self, toolkit, emit, cancelled, **limits):
        self.emit = emit
        self.cancelled = cancelled
        super().__init__(toolkit, **limits)

    def route_intent(self, state):
        decision = super().route_intent(state)
        if decision.get("intent") == "create_ticket":
            return {**decision, "route": "deny", "reason": "investigation_read_only"}
        return decision

    def _call(self, state, name, arguments):
        if self.cancelled.is_set():
            raise BusinessError(409, "investigation_cancelled")
        self.emit({"kind": "tool_started", "name": name})
        result, trace = super()._call(state, name, arguments)
        self.emit({"kind": "tool_finished", "name": name, "ok": result["ok"]})
        return result, trace


async def investigation_events(service, actor, token, query, embedder):
    loop = asyncio.get_running_loop()
    events = asyncio.Queue()
    cancelled = Event()

    def emit(event):
        if not cancelled.is_set():
            loop.call_soon_threadsafe(events.put_nowait, event)

    def run():
        try:
            settings = Settings.from_env()
            settings.validate_local_policy()
            tools = InvestigationTools(service, actor.tenant_id, token,
                                       expected_principal=actor.principal_id, embedder=embedder)
            workflow = InvestigationWorkflow(tools, emit, cancelled, max_tool_rounds=settings.max_tool_rounds,
                                             timeout_seconds=settings.timeout_seconds)
            result = workflow.run(query)
            record = result.get("record") or {}
            record_evidence = {key: record[key] for key in ("order_id", "payment_id", "refund_id",
                               "ticket_id", "customer_id", "status") if key in record}
            citations = [{key: item.get(key) for key in ("citation_id", "source", "excerpt")}
                         for item in result.get("citations") or []]
            emit({"kind": "result", "status": result["status"], "reason": result.get("reason"),
                  "reply": result["reply"], "record": record_evidence, "citations": citations})
        except Exception:
            emit({"kind": "error"})
        finally:
            emit(None)

    task = asyncio.create_task(asyncio.to_thread(run))
    try:
        yield '{"kind":"started"}\n'
        while (event := await events.get()) is not None:
            yield json.dumps(event, ensure_ascii=False, default=str) + "\n"
    finally:
        cancelled.set()
        task.cancel()
