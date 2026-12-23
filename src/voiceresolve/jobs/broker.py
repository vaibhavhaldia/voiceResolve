"""Celery transport and durable outbox relay for local-only workers."""

import os
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from ..business.provision import valid_tenant
from .store import due_delivery, delivery_result

TASK_NAME="voiceresolve.jobs.execute"


def queue_name(tenant):
    if not valid_tenant(tenant):
        raise ValueError("Invalid worker tenant")
    return f"vr.jobs.{tenant}"


def create_celery(tenant, *, broker_url=None, directory=None, execute_task=None):
    from celery import Celery
    from kombu import Queue

    queue=queue_name(tenant)
    url=broker_url or os.environ.get("VOICE_JOB_BROKER_URL","filesystem://")
    options={}
    if url=="filesystem://":
        root=Path(directory or os.environ.get("VOICE_JOB_BROKER_DIR","output/jobs/broker")).resolve()
        root.mkdir(parents=True,exist_ok=True,mode=0o700)
        if root.stat().st_mode&0o077:
            raise ValueError("Filesystem broker directory must be private (0700)")
        control=root/"control"
        control.mkdir(exist_ok=True,mode=0o700)
        options={"data_folder_in":str(root),"data_folder_out":str(root),"control_folder":str(control),
                 "polling_interval":.2}
    else:
        parsed=urlsplit(url)
        if (parsed.scheme!="redis" or parsed.hostname not in ("127.0.0.1","localhost","::1")
                or parsed.username or parsed.password or parsed.query or parsed.fragment
                or not parsed.port or not parsed.path.removeprefix("/").isdigit()):
            raise ValueError("Only the private filesystem broker or a numeric local Redis/Valkey database is permitted")
        if parsed.hostname=="localhost":
            url=f"redis://127.0.0.1:{parsed.port}{parsed.path}"
    app=Celery("voiceresolve.jobs",broker=url)
    app.conf.update(broker_transport_options=options,broker_connection_retry_on_startup=True,
                    broker_connection_timeout=5,task_serializer="json",accept_content=["json"],
                    result_backend=None,task_ignore_result=True,task_acks_late=True,
                    task_reject_on_worker_lost=True,worker_prefetch_multiplier=1,
                    task_default_queue=queue,task_queues=(Queue(queue),),worker_enable_remote_control=False)
    if execute_task is not None:
        @app.task(name=TASK_NAME)
        def run(tenant_id,job_id):
            if tenant_id!=tenant:
                raise ValueError("Task tenant does not match configured worker")
            return execute_task(job_id)
    return app


def dispatch_ready(database,tenant,app,*,limit=50):
    sent=failed=0
    for _ in range(limit):
        delivery=due_delivery(database,tenant)
        if delivery is None:
            break
        try:
            app.send_task(TASK_NAME,args=[tenant,str(delivery["job_id"])],queue=queue_name(tenant),
                          task_id=uuid4().hex,retry=False)
        except Exception:
            delivery_result(database,tenant,delivery,False)
            failed+=1
        else:
            delivery_result(database,tenant,delivery,True)
            sent+=1
    return {"tenant_id":tenant,"published":sent,"failed":failed}
