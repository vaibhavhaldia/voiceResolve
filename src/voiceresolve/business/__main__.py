"""Local provisioning and API entry point."""

import argparse
import asyncio
from datetime import date
import json
import os
from pathlib import Path

import psycopg

from .database import Database, SCHEMA_VERSION, migrate
from .service import BusinessError
from .provision import provision_demo, provision_principal, provision_tenant, rotate_token


def _save_credentials(path: Path, action):
    """Create a private credential file once; never overwrite existing credentials."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            credentials = action()
            json.dump({"credentials": credentials}, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    print(json.dumps({"credentials_file": str(path), "new_credentials": len(credentials)}))


def main():
    parser = argparse.ArgumentParser(description="VoiceResolve local business service")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="Initialize business schema using the local admin DSN")
    seed = commands.add_parser("seed-demo", help="Provision commerce and fintech synthetic records")
    seed.add_argument("--credentials", type=Path, default=Path("output/business/demo-access.json"))
    provision = commands.add_parser("provision-tenant", help="Provision a tenant and initial administrator")
    provision.add_argument("tenant_id")
    provision.add_argument("--name", required=True)
    provision.add_argument("--kind", required=True, choices=("commerce", "fintech"))
    provision.add_argument("--credentials", type=Path, required=True)
    principal = commands.add_parser("provision-principal", help="Create a role-bound tenant identity")
    principal.add_argument("tenant_id")
    principal.add_argument("principal_id")
    principal.add_argument("--role", required=True, choices=("tenant_admin", "support_agent", "customer"))
    principal.add_argument("--customer-id")
    principal.add_argument("--credentials", type=Path, required=True)
    rotate = commands.add_parser("rotate-token", help="Rotate an active principal's credential")
    rotate.add_argument("tenant_id")
    rotate.add_argument("principal_id")
    rotate.add_argument("--credentials", type=Path, required=True)
    ingest = commands.add_parser("policy-ingest", help="Ingest a tenant policy manifest and local dense index")
    ingest.add_argument("manifest", type=Path)
    ingest.add_argument("--embedding-model")
    benchmark = commands.add_parser("policy-benchmark", help="Compare dense and hybrid policy retrieval")
    benchmark.add_argument("manifest", type=Path)
    benchmark.add_argument("--credentials", type=Path, default=Path("output/business/demo-access.json"))
    benchmark.add_argument("--output", type=Path)
    benchmark.add_argument("--embedding-model")
    benchmark.add_argument("--as-of", type=date.fromisoformat)
    def identity_options(command, *, writes=True):
        command.add_argument("--tenant", required=True)
        command.add_argument("--principal", required=True)
        command.add_argument("--credentials", type=Path, default=Path("output/business/demo-access.json"))
        if writes:
            command.add_argument("--allow-ticket-create", action="store_true",
                                 help="Explicitly enable scoped support-ticket writes for this invocation")

    mcp_server = commands.add_parser("mcp-server", help="Serve authenticated tools over local MCP stdio")
    identity_options(mcp_server)
    mcp_list = commands.add_parser("mcp-list", help="List tools over a real local MCP connection")
    identity_options(mcp_list)
    mcp_call = commands.add_parser("mcp-call", help="Invoke a validated tool over local MCP stdio")
    identity_options(mcp_call)
    mcp_call.add_argument("tool")
    mcp_call.add_argument("--arguments", default="{}", help="JSON object for the tool")
    workflow = commands.add_parser("workflow", help="Execute the tenant-bound LangGraph support workflow")
    identity_options(workflow)
    workflow.add_argument("--variant", choices=("single", "specialist"), default="single")
    workflow.add_argument("query")
    workflow.add_argument("--request-id", help="Stable ID for safe retry of an explicitly enabled ticket request")
    workflow_actions = {"workflow-status": "Inspect the latest durable checkpoint",
                        "workflow-approve": "Approve the exact stored ticket proposal",
                        "workflow-reject": "Reject a pending ticket proposal",
                        "workflow-resume": "Resume a checkpoint or reconcile an interrupted write"}
    for name, help_text in workflow_actions.items():
        action = commands.add_parser(name, help=help_text)
        identity_options(action, writes=False)
        action.add_argument("--request-id", required=True)
        action.add_argument("--variant", choices=("single", "specialist"), default="single")
        if name == "workflow-approve":
            action.add_argument("--proposal-sha256", help="Optional reviewed proposal fingerprint")
    provider_usage = commands.add_parser("provider-usage", help="Inspect scoped local provider access and usage")
    identity_options(provider_usage, writes=False)
    provider_usage.add_argument("--limit", type=int, default=20)
    provider_set = commands.add_parser("provider-set", help="Set a tenant local provider capability (admin DSN)")
    provider_set.add_argument("--tenant", required=True)
    provider_set.add_argument("--capability", choices=("embedding", "stt", "tts"), required=True)
    switch = provider_set.add_mutually_exclusive_group(required=True)
    switch.add_argument("--enable", action="store_true")
    switch.add_argument("--disable", action="store_true")
    commands.add_parser("check", help="Verify restricted runtime role and RLS")
    serve = commands.add_parser("serve", help="Start the business HTTP API on loopback")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--webhook-keys", type=Path, help="Private tenant webhook key file")
    serve.add_argument("--callback-routes", type=Path, help="Trusted local callback destination map")
    args = parser.parse_args()
    try:
        if args.command == "provider-usage":
            from pydantic_core import to_jsonable_python
            from .provider_access import usage_report
            from .tools import BusinessTools, Credential
            toolkit = BusinessTools.from_credential(Credential.load(args.credentials, args.tenant, args.principal))
            with toolkit.authenticated() as repo:
                result = usage_report(repo, limit=args.limit)
            print(json.dumps(to_jsonable_python(result), ensure_ascii=False, indent=2))
            return
        if args.command == "provider-set":
            from .provider_access import set_provider_access
            result = set_provider_access(os.environ.get("VOICE_BUSINESS_ADMIN_DSN", ""),
                                         args.tenant, args.capability, args.enable)
            print(json.dumps(result))
            return
        if args.command in {"mcp-server", "mcp-list", "mcp-call", "workflow", *workflow_actions}:
            from .tools import BusinessTools, Credential
            credential = Credential.load(args.credentials, args.tenant, args.principal)
            if args.command in {"mcp-list", "mcp-call"}:
                from .mcp_server import client_request
                arguments = json.loads(args.arguments) if args.command == "mcp-call" else None
                if arguments is not None and not isinstance(arguments, dict):
                    raise ValueError("MCP arguments must be a JSON object")
                result = asyncio.run(client_request(args.credentials, args.tenant, args.principal,
                                                    name=args.tool if args.command == "mcp-call" else None,
                                                    arguments=arguments,
                                                    allow_ticket_create=args.allow_ticket_create))
                print(json.dumps(result, ensure_ascii=False, indent=2))
                if result.get("is_error"):
                    raise SystemExit(1)
                return
            toolkit = BusinessTools.from_credential(credential, allow_ticket_create=getattr(args, "allow_ticket_create", False))
            if args.command == "mcp-server":
                from .mcp_server import serve_stdio
                asyncio.run(serve_stdio(toolkit))
            else:
                from ..config import Settings
                from .specialists import workflow_for
                graph = workflow_for(args.variant).from_settings(toolkit, Settings.from_env())
                if args.command == "workflow":
                    result = graph.run(args.query, request_id=args.request_id)
                elif args.command == "workflow-approve":
                    result = graph.approve(args.request_id, proposal_sha256=args.proposal_sha256)
                else:
                    result = {"workflow-status": graph.status, "workflow-reject": graph.reject,
                              "workflow-resume": graph.resume}[args.command](args.request_id)
                print(json.dumps(result, ensure_ascii=False, indent=2))
            return
        if args.command in {"policy-ingest", "policy-benchmark"}:
            from ..config import Settings
            from .policies.embedding import OllamaEmbedder
            embedder = OllamaEmbedder(Settings.from_env(), args.embedding_model or
                                     os.environ.get("VOICE_POLICY_EMBEDDING_MODEL", "nomic-embed-text:v1.5"))
            if args.command == "policy-ingest":
                from .policies.contracts import PolicyManifest
                from .policies.index import ingest
                result = ingest(os.environ.get("VOICE_BUSINESS_ADMIN_DSN", ""),
                                PolicyManifest.load(args.manifest), embedder)
            else:
                from .policies.benchmark import run_benchmark
                from .service import BusinessService
                result = run_benchmark(BusinessService(Database.from_env()), embedder,
                                       args.manifest, args.credentials, as_of=args.as_of)
                if args.output:
                    args.output.parent.mkdir(parents=True, exist_ok=True)
                    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return
        if args.command in {"check", "serve"}:
            database = Database.from_env()
            if args.command == "check":
                database.check()
                print(json.dumps({"status": "ok", "role": "vr_business_app", "row_level_security": "enforced"}))
            else:
                import uvicorn
                from .api import create_app
                if not 1 <= args.port <= 65535:
                    parser.error("--port must be between 1 and 65535")
                from ..telephony.webhooks import WebhookKeys
                key_path = args.webhook_keys or os.environ.get("VOICE_TELEPHONY_WEBHOOK_KEYS_FILE")
                keys = WebhookKeys.load(Path(key_path)) if key_path else None
                from ..telephony.inbound import InboundRoutes
                routes = InboundRoutes.load(args.callback_routes) if args.callback_routes else None
                uvicorn.run(create_app(database, webhook_keys=keys, callback_routes=routes), host="127.0.0.1", port=args.port, access_log=False)
            return
        admin = os.environ.get("VOICE_BUSINESS_ADMIN_DSN", "")
        if args.command == "migrate":
            migrate(admin)
            print(json.dumps({"schema_version": SCHEMA_VERSION, "status": "ready"}))
        elif args.command == "seed-demo":
            _save_credentials(args.credentials, lambda: provision_demo(admin))
        elif args.command == "provision-tenant":
            _save_credentials(args.credentials,
                              lambda: provision_tenant(admin, args.tenant_id, args.name, args.kind))
        elif args.command == "provision-principal":
            _save_credentials(args.credentials, lambda: provision_principal(
                admin, args.tenant_id, args.principal_id, args.role, args.customer_id))
        else:
            _save_credentials(args.credentials, lambda: [rotate_token(admin, args.tenant_id, args.principal_id)])
    except BusinessError as error:
        raise SystemExit(error.code) from None
    except FileExistsError:
        raise SystemExit("Credential file already exists; choose a new output path or use the saved credentials") from None
    except psycopg.Error as error:
        raise SystemExit(f"Business database operation failed ({type(error).__name__})") from None
    except (ValueError, RuntimeError, OSError) as error:
        raise SystemExit(str(error)) from None


if __name__ == "__main__":
    main()
