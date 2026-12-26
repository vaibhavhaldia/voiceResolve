"""Append-only workflow checkpoints, serialized per authenticated request."""

from contextlib import contextmanager
from dataclasses import asdict
from hashlib import sha256
import json

from psycopg.types.json import Jsonb

from ..privacy import sanitized
from .service import BusinessError


def proposal_digest(proposal: dict) -> str:
    return sha256(json.dumps(proposal, sort_keys=True, ensure_ascii=False,
                             separators=(",", ":")).encode()).hexdigest()


class WorkflowStore:
    def __init__(self, toolkit):
        self.toolkit = toolkit

    @contextmanager
    def lock(self, request_id):
        # A separate connection keeps the advisory lock until the whole invocation
        # ends. Every snapshot commits on its own authenticated connection.
        with self.toolkit.authenticated() as repo:
            actor = asdict(repo.actor)
            key = json.dumps([actor["tenant_id"], actor["principal_id"], request_id])
            acquired = repo._conn.execute(
                "SELECT pg_try_advisory_lock(hashtextextended(%s,0)) AS acquired",
                (key,),
            ).fetchone()["acquired"]
            if not acquired:
                raise BusinessError(409, "workflow_busy")
            yield actor, repo.policy

    def latest(self, request_id):
        with self.toolkit.authenticated() as repo:
            row = repo._conn.execute(
                """SELECT state FROM voice_business.workflow_checkpoints
                   WHERE tenant_id=%s AND principal_id=%s AND request_id=%s
                   ORDER BY sequence DESC LIMIT 1""",
                (repo.actor.tenant_id, repo.actor.principal_id, request_id),
            ).fetchone()
            return row["state"] if row else None

    def save(self, state):
        state["checkpoint_sequence"] = state.get("checkpoint_sequence", 0) + 1
        with self.toolkit.authenticated() as repo:
            repo._conn.execute(
                """INSERT INTO voice_business.workflow_checkpoints
                   (tenant_id,principal_id,request_id,sequence,state) VALUES (%s,%s,%s,%s,%s)""",
                (repo.actor.tenant_id, repo.actor.principal_id, state["request_id"],
                 state["checkpoint_sequence"], Jsonb(sanitized(state))),
            )
        return state
