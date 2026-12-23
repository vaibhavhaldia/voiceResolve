"""Tenant-scoped Celery worker execution; PostgreSQL owns attempts and retries."""

import asyncio
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from ..audio import read_wav
from ..business.service import BusinessError, BusinessService
from ..business.tools import BusinessTools, Credential
from ..telephony.outbound import CallStore, request_for, run_outbound
from ..telephony.inbound import InboundRoutes
from .callbacks import CallbackCallStore, _consent, CALLBACK_WINDOW_SECONDS
from .store import claim, finish, worker_scope


@dataclass(frozen=True)
class WorkerConfig:
    tenant: str
    credentials: Path
    routes: Path
    callback_wav: Path
    providers: str


def _callback(database, job, config, settings):
    from ..telephony.__main__ import worker_factory
    tenant=config.tenant
    credential=Credential.load(config.credentials,tenant,"agent")
    toolkit=BusinessTools(BusinessService(database),tenant,credential.token,expected_principal=credential.principal_id)
    calls=CallStore(toolkit)
    request_id="callback-"+str(job["job_id"])
    try:
        prior=calls.get(request_id=request_id)
    except BusinessError as error:
        if error.code!="call_not_found":
            raise
    else:
        return _call_outcome(prior)
    with worker_scope(database,tenant) as conn:
        row=conn.execute(
            """SELECT c.*, (c.occurred_at>=clock_timestamp()-%s*interval '1 second') AS timely
               FROM voice_business.missed_calls c WHERE c.tenant_id=%s AND c.inbound_call_id=%s""",
            (CALLBACK_WINDOW_SECONDS,tenant,UUID(job["payload"]["inbound_call_id"])),
        ).fetchone()
        if not row or row["eligibility"]!="eligible" or not row["verified_destination"] or not row["timely"]:
            return ("skipped","callback_ineligible",None,False,False)
        if not _consent(conn,tenant,row["destination"]):
            return ("skipped","callback_consent_revoked",None,False,False)
        policy=conn.execute("SELECT business_enabled FROM voice_business.tenants WHERE tenant_id=%s",(tenant,)).fetchone()
        if not policy or not policy["business_enabled"]:
            return ("skipped","callback_ineligible",None,False,False)
    routes=InboundRoutes.load(config.routes)
    if routes.resolve(row["destination"])!=tenant:
        return ("skipped","callback_destination_forbidden",None,False,False)
    duration=min(30,settings.max_call_seconds)
    audio=read_wav(config.callback_wav,max_seconds=duration)
    request=request_for(request_id,row["destination"],"PCMU",config.providers,duration,audio)
    try:
        result,_=asyncio.run(run_outbound(CallbackCallStore(toolkit,job),routes,request,True,audio,settings,
                        lambda chosen,mode: worker_factory(chosen,mode,lambda _: None)))
    except BusinessError as error:
        if error.code in ("callback_ineligible","callback_consent_revoked","outbound_forbidden",
                          "outbound_destination_forbidden","invalid_outbound_duration",
                          "operation_disabled","operation_limit_reached"):
            return ("skipped",error.code,None,False,False)
        raise
    return _call_outcome(result["call"])


def _notification(database,job,config):
    from ..telephony.whatsapp import dispatch
    credential=Credential.load(config.credentials,config.tenant,"agent")
    toolkit=BusinessTools(BusinessService(database),config.tenant,credential.token,
                          expected_principal=credential.principal_id)
    with toolkit.authenticated() as repo:
        row=dispatch(repo,job)
    result={"notification_id":str(row["notification_id"]),"notification_status":row["status"]}
    if row["status"]=="simulated_delivered":
        return ("succeeded","notification_simulated_delivered",result,False,False)
    return ("skipped",row["detail"],result,False,False)


def _call_outcome(call):
    result={"call_id":str(call["call_id"]),"call_status":call["status"]}
    if call["status"]=="completed":
        return ("succeeded","callback_completed",result,False,False)
    if call["status"] in ("failed","timed_out","rejected","cancelled"):
        return ("failed","callback_"+call["status"],result,False,False)
    return ("uncertain","callback_pending_reconciliation",result,True,True)


def execute(database, config, settings, job_id, *, callback_runner=_callback):
    job=claim(database,config.tenant,UUID(str(job_id)))
    if job is None:
        return {"claimed":False}
    try:
        if job["kind"]=="fixture":
            if job["attempts"]<=job["payload"]["fail_first"]:
                outcome=("failed","fixture_transient_failure",None,True,False)
            else:
                outcome=("succeeded","fixture_completed",{"attempt":job["attempts"]},False,False)
        elif job["kind"]=="whatsapp_notification":
            outcome=_notification(database,job,config)
        else:
            outcome=callback_runner(database,job,config,settings)
    except Exception:
        # The stable outbound request is reconciled on retry before any new dispatch.
        outcome=("failed","worker_transient_failure",None,True,job["kind"]=="missed_callback")
    status,detail,result,retry,uncertain=outcome
    committed=finish(database,config.tenant,job,status,detail,result,retry=retry,uncertain=uncertain)
    return {"claimed":True,"committed":committed,"attempt":job["attempts"]}
