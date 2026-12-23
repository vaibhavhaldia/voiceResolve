"""Developer-facing codec and local inbound SIP acceptance commands."""

import argparse
import asyncio
import json
from pathlib import Path
import signal
import time
import struct
import math

from ..audio import read_wav, write_wav
from ..config import Settings
from ..contracts import Audio, Transcript
from ..live.worker import VoiceWorker
from ..prompts import SYSTEM_PROMPT
from .codecs import CLOCK_RATE, Codec, decode_pcm, packet_audio
from .inbound import InboundRoutes, SIPGateway
from .probe import SIPProbe, SIPRejected
from .rtp import RTPReceiver, RTPSender

ROUTES = Path("config/telephony/inbound-routes.json")
WEBHOOK_KEYS = Path("output/telephony/webhook-keys.json")


class _FixtureSTT:
    async def transcribe(self, audio, turn):
        return Transcript("Hello, I need support.", "en")


class _FixtureLLM:
    async def generate(self, messages, turn):
        return "VoiceResolve local inbound test reply."


class _FixtureTTS:
    async def synthesize(self, text, turn):
        pcm = b"".join(struct.pack("<h", int(2000 * math.sin(index * math.tau * 440 / 16000)))
                       for index in range(3200))
        return Audio(pcm, 16000)


def worker_factory(settings, mode, emit):
    if mode == "fake":
        stt, llm, tts = _FixtureSTT(), _FixtureLLM(), _FixtureTTS()
    else:
        from ..providers.whisper import WhisperSTT
        from ..providers.ollama import OllamaLLM
        from ..providers.platform import PlatformTTS
        stt, llm, tts = WhisperSTT(settings), OllamaLLM(settings), PlatformTTS(settings)

    def build(scope):
        def voice_event(event):
            # Lifecycle metrics only. The caller URI and transcript are not logged.
            emit({"schema_version": 1, "event": event.name, "tenant_id": event.turn.tenant_id,
                  "session_id": event.turn.session_id, "turn_id": event.turn.turn_id,
                  "trace_id": event.turn.trace_id, "elapsed_ms": event.elapsed_ms,
                  "audio_offset_ms": event.audio_offset_ms, "reason": event.reason,
                  "error_type": event.error_type})
        return VoiceWorker(settings, scope, stt, llm, tts, voice_event,
                           SYSTEM_PROMPT + " This phone caller's identity has not been verified.")
    return build


def _write(path, audio):
    path.parent.mkdir(parents=True, exist_ok=True)
    write_wav(path, audio)


def codec_roundtrip(audio, codec):
    sender, receiver = RTPSender(codec), RTPReceiver(codec)
    pcm = b"".join(receiver.accept(sender.packet(payload, marker=index == 0))
                   for index, payload in enumerate(packet_audio(audio, codec)))
    decoded = Audio(pcm, CLOCK_RATE)
    return decoded, {"codec": codec.name, "payload_type": codec.payload_type, "rtp_clock_hz": CLOCK_RATE,
                     "packet_duration_ms": 20, "input_audio_ms": audio.duration_seconds * 1000,
                     "decoded_audio_ms": decoded.duration_seconds * 1000, "sent_packets": sender.sent,
                     **receiver.metrics()}


async def _serve(args, settings):
    def emit(event):
        print(json.dumps(event), flush=True)
    gateway = SIPGateway(settings, InboundRoutes.load(args.routes), worker_factory(settings, args.providers, emit), emit)
    await gateway.start(args.port)
    print(json.dumps({"status": "listening", "host": "127.0.0.1", "port": gateway.port,
                      "provider_mode": args.providers, "pstn_enabled": False}), flush=True)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    try:
        await stop.wait()
    finally:
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.remove_signal_handler(sig)
        await gateway.close()


async def _probe(args, settings):
    audio = read_wav(args.wav, max_seconds=settings.max_call_seconds)
    gateway = None
    events = []
    port = getattr(args, "port", None)
    try:
        if args.command == "simulate":
            gateway = SIPGateway(settings, InboundRoutes.load(args.routes),
                                 worker_factory(settings, args.providers, events.append), events.append)
            await gateway.start()
            port = gateway.port
        result = await SIPProbe(settings, args.dial, port, Codec[args.codec]).run(audio)
        # The server's BYE cleanup may complete on the next loop iteration.
        if gateway:
            await asyncio.sleep(.03)
        _write(args.output, result.audio)
        report = {"status": "completed", "channel": "sip_local", "pstn_enabled": False,
                  "codec": result.codec.name, "sip_statuses": result.signaling,
                  "sent_rtp_packets": result.sent_packets, "received_rtp_packets": result.received_packets,
                  "concealed_reply_packets": result.concealed_packets,
                  "reply_audio_ms": result.audio.duration_seconds * 1000, "output": str(args.output)}
        if gateway:
            report.update(provider_mode=args.providers, events=events)
        print(json.dumps(report, indent=2))
    finally:
        if gateway:
            await gateway.close()


def _call_store(args):
    from ..business.tools import BusinessTools, Credential
    from .outbound import CallStore
    return CallStore(BusinessTools.from_credential(Credential.load(args.credentials, args.tenant, args.principal)))


def _json(value):
    from pydantic_core import to_jsonable_python
    print(json.dumps(to_jsonable_python(value), indent=2))


async def _outbound(args, settings):
    from .outbound import request_for, run_outbound
    selected = args.max_seconds if args.max_seconds is not None else settings.max_call_seconds
    audio = read_wav(args.wav, max_seconds=settings.max_call_seconds)
    if args.retention_days is not None and not args.recording_consent:
        raise ValueError("Recording retention requires explicit synthetic recording consent")
    retention = (args.retention_days if args.retention_days is not None else 7) if args.recording_consent else None
    request = request_for(args.request_id, args.dial, args.codec, args.providers, selected, audio,
                          recording_retention_days=retention)
    report, result = await run_outbound(_call_store(args), InboundRoutes.load(args.routes),
                                        request, args.approve, audio, settings,
                                        lambda chosen, mode: worker_factory(chosen, mode, lambda _: None))
    if result is not None:
        _write(args.output, result.audio)
        report["media"] = {"output": str(args.output), "sip_statuses": result.signaling,
                           "sent_rtp_packets": result.sent_packets, "received_rtp_packets": result.received_packets,
                           "reply_audio_ms": result.audio.duration_seconds * 1000}
    _json(report)
    if report["call"]["status"] != "completed":
        raise SystemExit(1)


def _webhook_send(args):
    from .webhooks import WebhookKeys
    import httpx
    if not 1 <= args.port <= 65535:
        raise ValueError("Invalid local HTTP port")
    keys = WebhookKeys.load(args.key_file)
    if args.command == "webhook-send-missed":
        event = {"schema_version": 1, "event_type": "missed_call", "event_id": args.event_id,
                 "inbound_call_id": args.inbound_call_id, "destination": args.dial,
                 "reason": args.reason, "verified_destination": args.verified_destination,
                 "occurred_at": args.occurred_at}
    else:
        event = {"schema_version": 1, "event_id": args.event_id,
                 "call_id": args.call_id, "status": args.status}
    body = json.dumps(event, separators=(",", ":"), sort_keys=True).encode()
    timestamp = str(args.timestamp if args.timestamp is not None else int(time.time()))
    signature = keys.sign(args.tenant, args.key_id, timestamp, body)
    if args.tamper:
        body += b" "
    with httpx.Client(trust_env=False, follow_redirects=False, timeout=10) as client:
        result = client.post(f"http://127.0.0.1:{args.port}/v1/tenants/{args.tenant}/telephony/webhooks/sip-local",
                             content=body, headers={"Content-Type": "application/json",
                                                    "X-Voice-Key-Id": args.key_id,
                                                    "X-Voice-Timestamp": timestamp,
                                                    "X-Voice-Signature": signature})
    _json({"http_status": result.status_code, "result": result.json()})
    if result.status_code != 200:
        raise SystemExit(1)


def main():
    parser = argparse.ArgumentParser(description="VoiceResolve local-only SIP/RTP development harness")
    commands = parser.add_subparsers(dest="command", required=True)
    codec = commands.add_parser("codec-roundtrip", help="Round-trip a PCM WAV through real G.711 RTP packets")
    codec.add_argument("wav", type=Path)
    codec.add_argument("output", type=Path)
    codec.add_argument("--codec", choices=tuple(item.name for item in Codec), default="PCMU")
    serve = commands.add_parser("serve", help="Listen for inbound SIP on IPv4 loopback")
    serve.add_argument("--port", type=int, default=5060)
    serve.add_argument("--routes", type=Path, default=ROUTES)
    serve.add_argument("--providers", choices=("fake", "local"), default="local")
    for name in ("simulate", "probe"):
        probe = commands.add_parser(name, help="Make one controlled local SIP test call")
        probe.add_argument("wav", type=Path)
        probe.add_argument("output", type=Path)
        probe.add_argument("--dial", default="7001")
        probe.add_argument("--codec", choices=tuple(item.name for item in Codec), default="PCMU")
        if name == "probe":
            probe.add_argument("--port", type=int, default=5060)
        if name == "simulate":
            probe.add_argument("--routes", type=Path, default=ROUTES)
            probe.add_argument("--providers", choices=("fake", "local"), default="fake")
    def identity_options(command):
        command.add_argument("--tenant", required=True)
        command.add_argument("--principal", required=True)
        command.add_argument("--credentials", type=Path, default=Path("output/business/demo-access.json"))

    outbound = commands.add_parser("outbound", help="Authorize and execute one durable local outbound SIP call")
    identity_options(outbound)
    outbound.add_argument("wav", type=Path)
    outbound.add_argument("output", type=Path)
    outbound.add_argument("--request-id", required=True)
    outbound.add_argument("--approve", action="store_true")
    outbound.add_argument("--dial", required=True)
    outbound.add_argument("--routes", type=Path, default=ROUTES)
    outbound.add_argument("--codec", choices=tuple(item.name for item in Codec), default="PCMU")
    outbound.add_argument("--providers", choices=("fake", "local"), default="fake")
    outbound.add_argument("--max-seconds", type=int)
    outbound.add_argument("--recording-consent", action="store_true",
                          help="Explicitly attest to consent for this synthetic local call recording")
    outbound.add_argument("--retention-days", type=int, help="Private recording retention, 1-30 days (default 7)")
    for name in ("outbound-status", "outbound-cancel"):
        operation = commands.add_parser(name, help="Inspect or cancel an authorized outbound call")
        identity_options(operation)
        selected = operation.add_mutually_exclusive_group(required=True)
        selected.add_argument("--call-id")
        selected.add_argument("--request-id")

    queue = commands.add_parser("handoff-list", help="Inspect the tenant's unresolved human-support queue")
    identity_options(queue)
    queue.add_argument("--status", choices=("queued","accepted","resolved"))
    queue.add_argument("--limit", type=int, default=50)
    for name in ("handoff-accept","handoff-resolve"):
        action = commands.add_parser(name, help="Claim or resolve a human-support follow-up")
        identity_options(action)
        action.add_argument("--handoff-id", required=True)
    for name in ("recording-status","recording-play","recording-revoke","recording-purge"):
        command=commands.add_parser(name,help="Access or manage consented private call recordings")
        identity_options(command)
        if name!="recording-purge":
            command.add_argument("--call-id", required=True)
        if name=="recording-play":
            command.add_argument("--output", type=Path, help="Private local WAV export instead of direct playback")

    policy=commands.add_parser("operation-policy",help="Inspect or update tenant kill switch and daily request limits")
    identity_options(policy)
    switch=policy.add_mutually_exclusive_group()
    switch.add_argument("--enable",action="store_true")
    switch.add_argument("--disable",action="store_true")
    policy.add_argument("--call-limit",type=int)
    policy.add_argument("--message-limit",type=int)
    quote=commands.add_parser("billable-plan",help="Prepare an exact hypothetical external-operation quote")
    identity_options(quote)
    quote.add_argument("--channel",choices=("pstn","whatsapp"),required=True)
    quote.add_argument("--destination",required=True)
    quote.add_argument("--max-seconds",type=int,default=0)
    quote.add_argument("--estimate-usd",required=True)
    for name in ("billable-approve","billable-check"):
        item=commands.add_parser(name,help="Review exact billable approval or check external admission")
        identity_options(item)
        item.add_argument("--quote-id",required=True)
        if name=="billable-approve":
            item.add_argument("--fingerprint",required=True)
            item.add_argument("--reject",action="store_true")
    wa_consent=commands.add_parser("whatsapp-consent",help="Record synthetic recipient consent")
    identity_options(wa_consent)
    wa_consent.add_argument("--customer",required=True)
    wa_consent.add_argument("--recipient",required=True)
    wa_consent.add_argument("--valid-minutes",type=int,default=1440)
    consent_choice=wa_consent.add_mutually_exclusive_group(required=True)
    consent_choice.add_argument("--grant",action="store_true")
    consent_choice.add_argument("--revoke",action="store_true")
    wa_queue=commands.add_parser("whatsapp-queue",help="Queue a consented simulated ticket message")
    identity_options(wa_queue)
    wa_queue.add_argument("--ticket-id",required=True)
    wa_queue.add_argument("--template",choices=("ticket_confirmation","ticket_followup"),required=True)
    wa_queue.add_argument("--request-id",required=True)
    wa_queue.add_argument("--approve",action="store_true")
    wa_status=commands.add_parser("whatsapp-status",help="Inspect a simulated notification and delivery job")
    identity_options(wa_status)
    wa_select=wa_status.add_mutually_exclusive_group(required=True)
    wa_select.add_argument("--notification-id")
    wa_select.add_argument("--request-id")
    keygen = commands.add_parser("webhook-keygen", help="Create a private local tenant HMAC key file")
    keygen.add_argument("--tenant", action="append", required=True)
    keygen.add_argument("--key-file", type=Path, default=WEBHOOK_KEYS)
    keygen.add_argument("--key-id", default="local-v1")
    hook = commands.add_parser("webhook-send", help="Send a signed synthetic event to the local business API")
    hook.add_argument("--tenant", required=True)
    hook.add_argument("--call-id", required=True)
    hook.add_argument("--event-id", required=True)
    hook.add_argument("--status", choices=("ringing", "answered", "completed", "rejected", "failed",
                                          "timed_out", "cancelled"), required=True)
    hook.add_argument("--key-file", type=Path, default=WEBHOOK_KEYS)
    hook.add_argument("--key-id", default="local-v1")
    hook.add_argument("--port", type=int, default=8000)
    hook.add_argument("--timestamp", type=int)
    hook.add_argument("--tamper", action="store_true", help="Simulate alteration after signing")
    missed = commands.add_parser("webhook-send-missed", help="Send a signed synthetic missed-call event")
    missed.add_argument("--tenant", required=True)
    missed.add_argument("--inbound-call-id", required=True)
    missed.add_argument("--event-id", required=True)
    missed.add_argument("--dial", required=True)
    missed.add_argument("--reason", choices=("no_answer","busy","abandoned"), default="no_answer")
    missed.add_argument("--verified-destination", action="store_true")
    missed.add_argument("--occurred-at", type=int, required=True)
    missed.add_argument("--key-file", type=Path, default=WEBHOOK_KEYS)
    missed.add_argument("--key-id", default="local-v1")
    missed.add_argument("--port", type=int, default=8000)
    missed.add_argument("--timestamp", type=int)
    missed.add_argument("--tamper", action="store_true")
    args = parser.parse_args()
    try:
        settings = Settings.from_env()
        if args.command == "codec-roundtrip":
            audio = read_wav(args.wav, max_seconds=settings.max_call_seconds)
            output, report = codec_roundtrip(audio, Codec[args.codec])
            _write(args.output, output)
            print(json.dumps({**report, "output": str(args.output)}, indent=2))
        elif args.command == "serve":
            asyncio.run(_serve(args, settings))
        elif args.command == "outbound":
            asyncio.run(_outbound(args, settings))
        elif args.command in ("outbound-status", "outbound-cancel"):
            store = _call_store(args)
            operation = store.get if args.command == "outbound-status" else store.cancel
            _json(operation(call_id=args.call_id, request_id=args.request_id))
        elif args.command.startswith("handoff-") or args.command.startswith("recording-"):
            from . import handoff,recordings
            store=_call_store(args)
            with store.toolkit.authenticated() as repo:
                if args.command=="handoff-list":
                    result=handoff.list_handoffs(repo,args.status,args.limit)
                elif args.command in ("handoff-accept","handoff-resolve"):
                    result=handoff.update_handoff(repo,args.handoff_id,args.command.split("-")[1])
                elif args.command=="recording-status":
                    result=recordings.metadata(repo,args.call_id)
                elif args.command=="recording-revoke":
                    result=recordings.revoke(repo,args.call_id)
                elif args.command=="recording-purge":
                    result=recordings.purge(repo)
                else:
                    audio=recordings.retrieve(repo,args.call_id)
                    result={"call_id":args.call_id,"duration_seconds":audio.duration_seconds,
                            "sample_rate":audio.sample_rate,"channels":audio.channels}
            if args.command=="recording-play":
                if args.output:
                    recordings.write_private(args.output,audio)
                    result["output"]=str(args.output)
                else:
                    from ..audio import play
                    play(audio)
            _json(result)
        elif args.command.startswith(("operation-","billable-","whatsapp-")):
            from . import operations,whatsapp
            store=_call_store(args)
            with store.toolkit.authenticated() as repo:
                if args.command=="operation-policy":
                    enabled=True if args.enable else False if args.disable else None
                    if enabled is not None or args.call_limit is not None or args.message_limit is not None:
                        result=operations.set_policy(repo,enabled=enabled,call_limit=args.call_limit,message_limit=args.message_limit)
                    else:
                        result=operations.policy_report(repo)
                elif args.command=="billable-plan":
                    result=operations.prepare_quote(repo,settings,args.channel,args.destination,args.max_seconds,args.estimate_usd)
                elif args.command=="billable-approve":
                    result=operations.decide_quote(repo,args.quote_id,args.fingerprint,approved=not args.reject)
                elif args.command=="billable-check":
                    result=operations.check_billable(repo,settings,args.quote_id)
                elif args.command=="whatsapp-consent":
                    result=whatsapp.consent(repo,args.customer,args.recipient,args.grant,args.valid_minutes)
                elif args.command=="whatsapp-queue":
                    result=whatsapp.queue_notification(repo,args.ticket_id,args.template,args.request_id,args.approve)
                else:
                    result=whatsapp.status(repo,notification_id=args.notification_id,request_id=args.request_id)
            _json(result)
        elif args.command == "webhook-keygen":
            from .webhooks import generate_keys
            _json(generate_keys(args.key_file, args.tenant, args.key_id))
        elif args.command in ("webhook-send", "webhook-send-missed"):
            _webhook_send(args)
        else:
            asyncio.run(_probe(args, settings))
    except SIPRejected as error:
        print(json.dumps({"status": "rejected", "sip_status": error.status}))
        raise SystemExit(1) from None
    except (ValueError, RuntimeError, OSError, TimeoutError) as error:
        raise SystemExit(f"{type(error).__name__}: {error}") from None
    except Exception as error:
        if args.command.startswith(("outbound", "webhook", "handoff-", "recording-", "operation-", "billable-", "whatsapp-")):
            from ..business.service import BusinessError
            if isinstance(error, BusinessError):
                print(json.dumps({"status": "denied", "error": error.code}))
                raise SystemExit(1) from None
            raise SystemExit(f"{type(error).__name__}: local telephony operation failed") from None
        raise


if __name__ == "__main__":
    main()
