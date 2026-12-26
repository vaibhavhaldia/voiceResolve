"""Owner-scoped call transcript projection and completed-session history."""

from datetime import datetime, timezone

from psycopg.types.json import Jsonb

from ..privacy import redact, sanitized
from ..business.database import set_scope


TERMINAL_TURNS = {"completed", "interrupted", "failed", "incomplete"}
MODES = {"conversation", "business"}


def _text(value):
    return redact(value)[:4096] if isinstance(value, str) else ""


def _scope(conn, actor):
    set_scope(conn, actor.tenant_id, actor.role, actor.customer_id or "", actor.principal_id)


def _summary(turns):
    counts = {status: sum(turn["status"] == status for turn in turns) for status in TERMINAL_TURNS}
    last = turns[-1] if turns else None
    outcome = "no_conversation"
    if last:
        if last["status"] != "completed":
            outcome = "needs_follow_up"
        elif last.get("business"):
            outcome = "verified_answer" if last["business"]["status"] == "answered" else "needs_follow_up"
        else:
            outcome = "answered"
    return {"outcome": outcome, "completed_turns": counts["completed"],
            "interrupted_turns": counts["interrupted"], "failed_turns": counts["failed"],
            "incomplete_turns": counts["incomplete"],
            "last_request": last["text"] if last else "", "last_reply": last["reply"] if last else "",
            "business": last.get("business") if last else None}


class MobileCallJournal:
    """Project the same server events used by the browser into a bounded authoritative snapshot."""

    def __init__(self, database, actor, mode, max_turns):
        self.database = database
        self.actor = actor
        self.mode = mode
        self.started_at = datetime.now(timezone.utc)
        self.max_turns = max_turns
        self.turns = {}
        self.active = None
        self.activity = "listening"
        self.ended_at = None
        self.saved = None

    def observe(self, event):
        name = event["name"]
        turn_id = (event.get("turn") or {}).get("turn_id")
        if not turn_id:
            return
        if turn_id not in self.turns and name in {"vad.speech_started", "stt.partial", "stt.final", "reply.completed"}:
            if len(self.turns) >= self.max_turns:
                return
            self.turns[turn_id] = {"turn_id": turn_id, "text": "", "language": None,
                                   "final": False, "reply": "", "status": "pending"}
            self.active = turn_id
            self.activity = "listening"
        turn = self.turns.get(turn_id)
        if turn is None or turn["status"] in TERMINAL_TURNS:
            return
        if name in {"turn.interrupted", "playback.interrupted", "turn.cancelled"}:
            turn["status"] = "interrupted"
        elif name in {"turn.failed", "media.failed"}:
            turn["status"] = "failed"
        elif name in {"stt.partial", "stt.final"} and (not turn["final"] or name == "stt.final"):
            transcript = event.get("transcript") or {}
            turn.update(text=_text(transcript.get("text")), language=transcript.get("language"),
                        final=name == "stt.final")
        elif name == "reply.completed":
            turn.update(reply=_text(event.get("text")), status="completed")
            if event.get("business"):
                turn["business"] = event["business"]
        if turn_id == self.active:
            if name in {"vad.endpoint", "stt.final", "llm.started"}:
                self.activity = "thinking"
            elif name == "playback.first_frame":
                self.activity = "speaking"
            elif turn["status"] in TERMINAL_TURNS:
                self.activity = "listening"

    def snapshot(self, session_id, state, reason, sequence):
        terminal = state in {"ended", "error"}
        turns = [dict(turn) for turn in self.turns.values()]
        if terminal:
            for turn in turns:
                if not turn["final"]:
                    turn["text"] = ""
                if turn["status"] == "pending":
                    turn["status"] = "incomplete" if state == "ended" else "failed"
        return {"session_id": session_id, "mode": self.mode, "state": state, "reason": reason,
                "sequence": sequence, "started_at": self.started_at.isoformat(),
                "ended_at": self.ended_at.isoformat() if self.ended_at else None,
                "activity": "ended" if terminal else self.activity, "turns": turns,
                "summary": _summary(turns), "history_saved": self.saved}

    def save(self, session_id, state, reason, sequence):
        self.ended_at = max(self.started_at, datetime.now(timezone.utc))
        data = self.snapshot(session_id, state, reason, sequence)
        with self.database.transaction() as conn:
            _scope(conn, self.actor)
            conn.execute("""INSERT INTO voice_business.mobile_voice_history
                (tenant_id,principal_id,session_id,started_at,ended_at,mode,state,reason,sequence,turns,summary)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (tenant_id,principal_id,session_id) DO NOTHING""",
                (self.actor.tenant_id, self.actor.principal_id, session_id, self.started_at, self.ended_at,
                 self.mode, state, reason, sequence, Jsonb(data["turns"]), Jsonb(data["summary"])))
        self.saved = True


def _serialize(row):
    result = dict(row)
    # Also protect history captured before structured text masking was introduced.
    for field in ("turns", "summary"):
        if field in result:
            result[field] = sanitized(result[field])
    for key in ("started_at", "ended_at"):
        result[key] = result[key].isoformat()
    return {**result, "activity": "ended", "history_saved": True}


def list_history(database, actor, limit=50, offset=0):
    with database.transaction() as conn:
        _scope(conn, actor)
        rows = conn.execute("""SELECT session_id,mode,state,reason,started_at,ended_at,sequence,summary
            FROM voice_business.mobile_voice_history WHERE tenant_id=%s AND principal_id=%s
            ORDER BY ended_at DESC,session_id DESC LIMIT %s OFFSET %s""",
            (actor.tenant_id, actor.principal_id, limit, offset)).fetchall()
    return [_serialize(row) for row in rows]


def get_history(database, actor, session_id):
    with database.transaction() as conn:
        _scope(conn, actor)
        row = conn.execute("""SELECT session_id,mode,state,reason,started_at,ended_at,sequence,turns,summary
            FROM voice_business.mobile_voice_history WHERE tenant_id=%s AND principal_id=%s AND session_id=%s""",
            (actor.tenant_id, actor.principal_id, session_id)).fetchone()
    return _serialize(row) if row else None
