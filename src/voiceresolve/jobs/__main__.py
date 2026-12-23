"""Operator and worker commands for the local durable job system."""

import argparse
import json
import time
from pathlib import Path

from ..business.database import Database
from ..business.service import BusinessError
from ..business.tools import Credential,BusinessTools
from ..config import Settings
from ..telephony.inbound import InboundRoutes
from .callbacks import set_consent, DEFAULT_ROUTES
from .store import enqueue_fixture,job_report


def emit(data):
    from pydantic_core import to_jsonable_python
    print(json.dumps(to_jsonable_python(data),indent=2),flush=True)


def main():
    parser=argparse.ArgumentParser(description="VoiceResolve local durable jobs")
    commands=parser.add_subparsers(dest="command",required=True)
    def identity(command):
        command.add_argument("--tenant",required=True)
        command.add_argument("--principal",required=True)
        command.add_argument("--credentials",type=Path,default=Path("output/business/demo-access.json"))
    demo=commands.add_parser("enqueue-fixture",help="Enqueue a deterministic retry fixture")
    identity(demo)
    demo.add_argument("--request-id",required=True)
    demo.add_argument("--fail-first",type=int,default=2)
    status=commands.add_parser("status")
    identity(status)
    select=status.add_mutually_exclusive_group(required=True)
    select.add_argument("--job-id")
    select.add_argument("--request-id")
    consent=commands.add_parser("callback-consent",help="Record or revoke verified local test-destination consent")
    identity(consent)
    consent.add_argument("--dial",required=True)
    consent.add_argument("--routes",type=Path,default=DEFAULT_ROUTES)
    consent.add_argument("--valid-minutes",type=int,default=1440)
    choice=consent.add_mutually_exclusive_group(required=True)
    choice.add_argument("--grant",action="store_true")
    choice.add_argument("--revoke",action="store_true")
    relay=commands.add_parser("dispatch",help="Publish due persistent outbox entries")
    relay.add_argument("--tenant",required=True)
    relay.add_argument("--watch",action="store_true")
    worker=commands.add_parser("worker",help="Run a tenant-bound Celery solo worker")
    worker.add_argument("--tenant",required=True)
    worker.add_argument("--credentials",type=Path,default=Path("output/business/demo-access.json"))
    worker.add_argument("--routes",type=Path,default=DEFAULT_ROUTES)
    worker.add_argument("--callback-wav",type=Path,default=Path("output/telephony/callback-greeting.wav"))
    worker.add_argument("--providers",choices=("fake","local"),default="fake")
    args=parser.parse_args()
    try:
        settings=Settings.from_env()
        if args.command in ("enqueue-fixture","status","callback-consent"):
            toolkit=BusinessTools.from_credential(Credential.load(args.credentials,args.tenant,args.principal))
            with toolkit.authenticated() as repo:
                if args.command=="enqueue-fixture":
                    row,created=enqueue_fixture(repo,args.request_id,args.fail_first)
                    result={"created":created,"job_id":row["job_id"],"status":row["status"]}
                elif args.command=="status":
                    result=job_report(repo,args.job_id,args.request_id)
                else:
                    result=set_consent(repo,InboundRoutes.load(args.routes),args.dial,args.grant,args.valid_minutes)
            emit(result)
        elif args.command=="dispatch":
            from .broker import create_celery,dispatch_ready
            database=Database.from_env()
            app=create_celery(args.tenant)
            while True:
                result=dispatch_ready(database,args.tenant,app)
                if not args.watch or result["published"] or result["failed"]:
                    emit(result)
                if not args.watch:
                    break
                time.sleep(1)
        else:
            from .broker import create_celery,queue_name
            from .worker import WorkerConfig,execute
            database=Database.from_env()
            config=WorkerConfig(args.tenant,args.credentials,args.routes,args.callback_wav,args.providers)
            app=create_celery(args.tenant,execute_task=lambda job_id:execute(database,config,settings,job_id))
            app.worker_main(["worker","--pool=solo","--concurrency=1","--queues",queue_name(args.tenant),
                             "--loglevel=INFO","--without-gossip","--without-mingle","--without-heartbeat"])
    except KeyboardInterrupt:
        return
    except BusinessError as error:
        emit({"status":"denied","error":error.code})
        raise SystemExit(1) from None
    except Exception as error:
        raise SystemExit(f"{type(error).__name__}: local jobs operation failed") from None


if __name__=="__main__":
    main()
