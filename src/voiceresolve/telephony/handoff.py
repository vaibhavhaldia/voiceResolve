"""Controlled human handoff and tenant staff follow-up queue."""

import re
from uuid import UUID, uuid4

_HUMAN = re.compile(
    r"\b(?:human (?:agent|support|representative)|(?:speak|talk|connect|transfer) (?:me )?"
    r"(?:to|with) (?:a |an |the )?(?:(?:real )?(?:customer support )?representative|person|human|agent|supervisor|manager)|"
    r"(?:agent|human|insaan) se (?:baat|bat)|human support|live agent|real person)\b"
    r"|इंसान|मानव|एजेंट से बात|अधिकारी से बात",
    re.I,
)
_NEGATED = re.compile(r"\b(?:don't|do not|no need to|don't need|no need for)\b.{0,35}"
                      r"\b(?:human|person|agent|representative|supervisor|manager)\b", re.I)
_CATEGORIES = (
    ("refund", r"\b(refund|return)\b|रिफंड|वापसी"),
    ("payment", r"\b(payment|transaction|charge|debit)\b|भुगतान|पेमेंट"),
    ("order", r"\b(order|delivery|parcel|shipment)\b|ऑर्डर|डिलीवरी"),
    ("complaint", r"\b(complaint|ticket|problem)\b|शिकायत"),
)
_FALLBACK = {
    "en": ("I've queued your request for human support. A live transfer is unavailable on this line.",
           "A live transfer is unavailable on this line. Please contact authorized human support."),
    "hi": ("मैंने मानव सहायता के लिए आपका अनुरोध दर्ज किया है। इस लाइन पर अभी लाइव ट्रांसफर उपलब्ध नहीं है।",
           "इस लाइन पर अभी लाइव ट्रांसफर उपलब्ध नहीं है। कृपया अधिकृत मानव सहायता से संपर्क करें।"),
    "hinglish": ("Maine human support ke liye request queue kar di hai. Is line par live transfer available nahi hai.",
                 "Is line par live transfer available nahi hai. Please authorized human support se contact karein."),
}


def human_requested(text: str) -> bool:
    return bool(_HUMAN.search(text) and not _NEGATED.search(text))


def transfer_summary(messages):
    """Extract bounded support context without retaining caller text or identifiers."""
    users = [message.content for message in messages if message.role == "user"]
    current = users[-1] if users else ""
    if re.search(r"[\u0900-\u097f]", current):
        language = "hi"
    elif re.search(r"\b(baat|karo|chahiye|insaan|mujhe)\b", current, re.I):
        language = "hinglish"
    else:
        language = "en"
    category = "general_support"
    for text in reversed(users):
        match = next((name for name, pattern in _CATEGORIES if re.search(pattern,text,re.I)),None)
        if match:
            category = match
            break
    return {"reason":"human_requested","category":category,"language":language,
            "user_turns":min(len(users),100),"identity_verified":False,
            "resolution":"unresolved","next_action":"verify_identity_and_review_request"}


class HandoffResponder:
    """Intercept an explicit human request before any automated answer generation."""

    def __init__(self, delegate, queue=None):
        self.delegate=delegate
        self.queue=queue
        self.handoff_requested=False

    async def generate(self,messages,turn):
        if not human_requested(messages[-1].content):
            return await self.delegate.generate(messages,turn)
        self.handoff_requested=True
        summary=transfer_summary(messages)
        queued=False
        if self.queue is not None:
            try:
                await self.queue(turn,summary)
            except Exception:
                # An unavailable queue must not be represented as a successful handoff.
                pass
            else:
                queued=True
        return _FALLBACK[summary["language"]][0 if queued else 1]


def queue_handoff(repo,call_id,turn,summary):
    from psycopg.types.json import Jsonb
    from ..business.service import BusinessError
    from .calls import authorize,load_call
    authorize(repo)
    tenant=repo.actor.tenant_id
    if tenant!=turn.tenant_id:
        raise BusinessError(403,"handoff_scope_mismatch")
    call=load_call(repo._conn,tenant,call_id,lock=True)
    existing=repo._conn.execute("SELECT * FROM voice_business.telephony_handoffs WHERE tenant_id=%s AND call_id=%s",
                                (tenant,call["call_id"])).fetchone()
    if existing:
        return existing
    if call["status"]!="answered":
        raise BusinessError(409,"handoff_call_inactive")
    # Only accept the known structured summary fields produced by the responder.
    if (set(summary)!={"reason","category","language","user_turns","identity_verified","resolution","next_action"}
            or summary["reason"]!="human_requested" or summary["category"] not in
            {name for name,_ in _CATEGORIES}|{"general_support"} or summary["language"] not in _FALLBACK
            or type(summary["user_turns"]) is not int or not 1<=summary["user_turns"]<=100
            or summary["identity_verified"] is not False or summary["resolution"]!="unresolved"
            or summary["next_action"]!="verify_identity_and_review_request"):
        raise BusinessError(422,"invalid_handoff_summary")
    return repo._conn.execute(
        """INSERT INTO voice_business.telephony_handoffs
           (tenant_id,handoff_id,call_id,requested_by,session_id,turn_id,summary,status)
           VALUES (%s,%s,%s,%s,%s,%s,%s,'queued') RETURNING *""",
        (tenant,uuid4(),call["call_id"],repo.actor.principal_id,turn.session_id,UUID(turn.turn_id),Jsonb(summary)),
    ).fetchone()


def list_handoffs(repo,status=None,limit=50):
    from ..business.service import BusinessError
    from .calls import authorize
    authorize(repo)
    if not 1<=limit<=100 or status not in (None,"queued","accepted","resolved"):
        raise BusinessError(422,"invalid_handoff_filter")
    return repo._conn.execute(
        """SELECT * FROM voice_business.telephony_handoffs WHERE tenant_id=%s
           AND (%s::text IS NULL OR status=%s) ORDER BY created_at DESC LIMIT %s""",
        (repo.actor.tenant_id,status,status,limit),
    ).fetchall()


def update_handoff(repo,handoff_id,action):
    from ..business.service import BusinessError
    from .calls import authorize
    authorize(repo)
    try:
        handoff_id=UUID(str(handoff_id))
    except ValueError:
        raise BusinessError(404,"handoff_not_found") from None
    conn=repo._conn
    tenant,actor=repo.actor.tenant_id,repo.actor.principal_id
    row=conn.execute("SELECT * FROM voice_business.telephony_handoffs WHERE tenant_id=%s AND handoff_id=%s FOR UPDATE",
                     (tenant,handoff_id)).fetchone()
    if row is None:
        raise BusinessError(404,"handoff_not_found")
    if action=="accept":
        if row["status"]=="accepted" and row["accepted_by"]==actor:
            return {**row,"applied":False}
        if row["status"]!="queued":
            raise BusinessError(409,"handoff_already_claimed")
        query="""UPDATE voice_business.telephony_handoffs SET status='accepted',accepted_by=%s,
                  accepted_at=clock_timestamp() WHERE tenant_id=%s AND handoff_id=%s RETURNING *"""
    elif action=="resolve":
        if row["status"]=="resolved" and (row["resolved_by"]==actor or repo.actor.role=="tenant_admin"):
            return {**row,"applied":False}
        if row["status"]!="accepted":
            raise BusinessError(409,"handoff_not_accepted")
        if row["accepted_by"]!=actor and repo.actor.role!="tenant_admin":
            raise BusinessError(403,"handoff_assignee_required")
        query="""UPDATE voice_business.telephony_handoffs SET status='resolved',resolved_by=%s,
                  resolved_at=clock_timestamp() WHERE tenant_id=%s AND handoff_id=%s RETURNING *"""
    else:
        raise ValueError("Invalid handoff action")
    return {**conn.execute(query,(actor,tenant,handoff_id)).fetchone(),"applied":True}
