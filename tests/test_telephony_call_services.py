"""Human fallback, consented RTP recording, private playback and retention."""

import asyncio
from dataclasses import replace
import io
from pathlib import Path
import struct
import wave

import pytest

psycopg=pytest.importorskip("psycopg")
pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from test_business_api import pg, auth
from test_business_workflow import toolkit
from voiceresolve.audio import read_wav
from voiceresolve.business.api import create_app
from voiceresolve.business.database import Database, set_scope
from voiceresolve.business.service import BusinessError
from voiceresolve.config import Settings
from voiceresolve.contracts import Audio, Message, Session, Transcript
from voiceresolve.telephony import handoff, recordings
from voiceresolve.telephony.__main__ import worker_factory
from voiceresolve.telephony.inbound import InboundRoutes
from voiceresolve.telephony.outbound import CallStore, request_for, run_outbound

ROUTES=InboundRoutes({"7001":"commerce","7002":"fintech"})
WAV=Path(__file__).resolve().parents[1]/"datasets/voice-en/1.0.0/audio/human-support.wav"


def store(pg,tenant="commerce",principal="agent"):
    return CallStore(toolkit(pg,tenant=tenant,principal=principal))


def reserve_call(pg,key,retention=None):
    calls=store(pg)
    audio=Audio(bytes(3200),16000)
    req=request_for(key,"7001","PCMU","fake",20,audio,recording_retention_days=retention)
    row,created=calls.reserve(ROUTES,req,True)
    assert created
    return calls,row["call_id"],req


def test_human_intent_summary_and_truthful_fallback():
    assert handoff.human_requested("I would like to speak with a real customer support representative.")
    assert handoff.human_requested("Connect me to a human agent")
    assert handoff.human_requested("मुझे एजेंट से बात करनी है")
    assert handoff.human_requested("agent se baat karna hai")
    assert not handoff.human_requested("I don't need a human agent")
    assert not handoff.human_requested("My refund status please")
    messages=(Message("user","Check refund VR-REF-9001 for customer A. Phone 9876543210."),
              Message("assistant","Can you clarify?"),Message("user","Speak to a human agent"))
    summary=handoff.transfer_summary(messages)
    assert summary["category"]=="refund" and summary["user_turns"]==2
    assert summary["identity_verified"] is False and summary["resolution"]=="unresolved"
    assert "9876543210" not in str(summary) and "VR-REF" not in str(summary)

    class Delegate:
        async def generate(self,messages,turn):
            return "normal answer"
    async def run():
        turn=Session("commerce").new_turn()
        normal=handoff.HandoffResponder(Delegate())
        assert await normal.generate((Message("user","Check my order"),),turn)=="normal answer"
        assert "unavailable" in await normal.generate(messages,turn)
        assert normal.handoff_requested
        requests=[]
        async def queue(turn,summary):
            requests.append((turn,summary))
        bound=handoff.HandoffResponder(Delegate(),queue)
        assert "queued your request" in await bound.generate(messages,turn)
        assert len(requests)==1
        async def failed(turn,summary):
            raise RuntimeError("queue unavailable")
        unavailable=handoff.HandoffResponder(Delegate(),failed)
        assert "queued" not in await unavailable.generate(messages,turn)
    asyncio.run(run())


def test_recording_buffer_bounds_and_stereo_alignment():
    now=[10.0]
    buffer=recordings.RecordingBuffer(1,clock=lambda:now[0])
    pcm=struct.pack("<160h",*([1000]*160))
    buffer.capture(0,pcm)
    assert buffer.audio() is None
    buffer.start()
    buffer.capture(0,pcm)
    now[0]+=.04
    buffer.capture(1,pcm)
    audio=buffer.audio()
    assert audio.channels==2 and audio.sample_rate==8000
    frames=struct.iter_unpack("<hh",audio.pcm)
    samples=list(frames)
    assert samples[0]==(1000,0) and samples[-1]==(0,1000)
    now[0]+=10
    buffer.capture(0,pcm)
    assert buffer.audio().duration_seconds<1
    buffer.revoke()
    assert buffer.audio() is None


def test_real_local_sip_handoff_and_private_recording(pg,tmp_path):
    calls=store(pg)
    audio=read_wav(WAV)
    req=request_for("handoff-recorded-test","7001","PCMU","fake",20,audio,recording_retention_days=1)
    settings=replace(Settings(),max_call_seconds=30)

    class HumanSTT:
        async def transcribe(self,audio,turn):
            return Transcript("Please check my refund. I want to speak with a human agent.","en")
    class BlockedLLM:
        async def generate(self,messages,turn):
            pytest.fail("Human handoff must intercept ordinary generation")

    def factory(chosen,mode):
        build=worker_factory(chosen,mode,lambda _:None)
        def make(scope):
            worker=build(scope)
            worker.stt=HumanSTT()
            worker.llm=BlockedLLM()
            return worker
        return make
    result,media=asyncio.run(run_outbound(calls,ROUTES,req,True,audio,settings,factory))
    call=result["call"]
    assert call["status"]=="completed" and media
    assert call["handoff"]["status"]=="queued"
    assert call["handoff"]["summary"]["category"]=="refund"
    assert call["recording"]["state"]=="available" and call["recording"]["playable"]
    call_id, handoff_id=call["call_id"],call["handoff"]["handoff_id"]
    with toolkit(pg,principal="agent").authenticated() as repo:
        recording=recordings.retrieve(repo,call_id)
        assert recording.channels==2 and recording.sample_rate==8000
        assert any(left for left,_ in struct.iter_unpack("<hh",recording.pcm))
        assert any(right for _,right in struct.iter_unpack("<hh",recording.pcm))
        out=tmp_path/"private.wav"
        recordings.write_private(out,recording)
        assert out.stat().st_mode&0o777==0o600
        with pytest.raises(FileExistsError):
            recordings.write_private(out,recording)
    with TestClient(create_app(Database(pg[1]))) as client:
        endpoint=f"/v1/tenants/commerce/telephony/calls/{call_id}/recording/audio"
        response=client.get(endpoint,headers=auth(pg,principal="agent"))
        assert response.status_code==200 and "no-store" in response.headers["cache-control"]
        with wave.open(io.BytesIO(response.content),"rb") as wav:
            assert (wav.getnchannels(),wav.getframerate())==(2,8000)
        assert client.get(endpoint,headers=auth(pg,principal="customer-1")).status_code==403
        assert client.get(endpoint.replace("commerce","fintech"),headers=auth(pg,"fintech","agent")).status_code==404
        queue=client.get("/v1/tenants/commerce/telephony/handoffs?status=queued",headers=auth(pg,principal="admin"))
        assert any(row["handoff_id"]==str(handoff_id) for row in queue.json()["items"])
        path=f"/v1/tenants/commerce/telephony/handoffs/{handoff_id}"
        assert client.post(path+"/accept",headers=auth(pg,"fintech","agent")).status_code==401
        accepted=client.post(path+"/accept",headers=auth(pg,principal="admin"))
        assert accepted.json()["status"]=="accepted"
        assert client.post(path+"/accept",headers=auth(pg,principal="admin")).json()["applied"] is False
        assert client.post(path+"/accept",headers=auth(pg,principal="agent")).status_code==409
        assert client.post(path+"/resolve",headers=auth(pg,principal="agent")).status_code==403
        assert client.post(path+"/resolve",headers=auth(pg,principal="admin")).json()["status"]=="resolved"
    with toolkit(pg,principal="agent").authenticated() as repo:
        assert recordings.revoke(repo,call_id)["state"]=="revoked"
        with pytest.raises(BusinessError,match="recording_unavailable"):
            recordings.retrieve(repo,call_id)
        assert recordings.revoke(repo,call_id)["applied"] is False
    with psycopg.connect(pg[0]) as conn:
        assert conn.execute("SELECT pcm FROM voice_business.telephony_recordings WHERE call_id=%s",(call_id,)).fetchone()[0] is None
        events=conn.execute("SELECT event FROM voice_business.telephony_recording_events WHERE call_id=%s ORDER BY created_at",(call_id,)).fetchall()
        assert [r[0] for r in events]==["consented","stored","accessed","accessed","revoked"]


def test_no_consent_recording_and_changed_retry_denied(pg):
    calls,call_id,req=reserve_call(pg,"no-recording-test")
    assert calls.get(call_id=call_id)["recording"] is None
    with toolkit(pg,principal="agent").authenticated() as repo:
        assert not recordings.allowed(repo,call_id)
        with pytest.raises(BusinessError,match="recording_not_found"):
            recordings.metadata(repo,call_id)
    with pytest.raises(BusinessError,match="outbound_idempotency_conflict"):
        calls.reserve(ROUTES,replace(req,recording_retention_days=1),True)
    calls.advance(call_id,"cancelled","test_cleanup")


def test_expiry_blocks_playback_before_purge_and_preserves_audit(pg):
    calls,call_id,_=reserve_call(pg,"retained-recording-test",1)
    calls.advance(call_id,"answered","test_answer")
    calls.advance(call_id,"completed","test_end")
    audio=Audio(struct.pack("<4h",100,200,300,400),8000,2)
    with toolkit(pg,principal="agent").authenticated() as repo:
        assert recordings.save(repo,call_id,audio)["state"]=="available"
        with pytest.raises(BusinessError,match="recording_purge_forbidden"):
            recordings.purge(repo)
    with psycopg.connect(pg[0]) as conn:
        conn.execute("UPDATE voice_business.telephony_recordings SET expires_at=clock_timestamp()-interval '1 second' WHERE call_id=%s",(call_id,))
    with toolkit(pg,principal="agent").authenticated() as repo:
        assert not recordings.metadata(repo,call_id)["playable"]
        with pytest.raises(BusinessError,match="recording_unavailable"):
            recordings.retrieve(repo,call_id)
        assert recordings.save(repo,call_id,audio) is None
    with toolkit(pg,tenant="fintech",principal="admin").authenticated() as repo:
        assert recordings.purge(repo)["expired"]==0
    with toolkit(pg,principal="admin").authenticated() as repo:
        assert recordings.purge(repo)["expired"]==1
        assert recordings.metadata(repo,call_id)["state"]=="expired"
    with psycopg.connect(pg[0]) as conn:
        assert conn.execute("SELECT pcm FROM voice_business.telephony_recordings WHERE call_id=%s",(call_id,)).fetchone()[0] is None
        assert conn.execute("SELECT count(*) FROM voice_business.telephony_recording_events WHERE call_id=%s AND event='expired'",(call_id,)).fetchone()[0]==1


def test_revoking_active_call_prevents_final_recording(pg):
    audio=read_wav(WAV)
    calls=store(pg)
    req=request_for("revoked-active-recording","7001","PCMU","fake",20,audio,recording_retention_days=1)
    settings=replace(Settings(),max_call_seconds=30)
    async def run():
        task=asyncio.create_task(run_outbound(calls,ROUTES,req,True,audio,settings,
                                   lambda chosen,mode:worker_factory(chosen,mode,lambda _:None)))
        try:
            async with asyncio.timeout(6):
                while True:
                    try:
                        row=await asyncio.to_thread(calls.get,request_id=req.request_id)
                    except BusinessError:
                        await asyncio.sleep(.03)
                        continue
                    if row["status"]=="answered":
                        break
                    await asyncio.sleep(.03)
            await asyncio.sleep(.3)
            with toolkit(pg,principal="agent").authenticated() as repo:
                assert recordings.revoke(repo,row["call_id"])["applied"]
            report,_=await task
            assert report["call"]["status"]=="completed"
            assert report["call"]["recording"]["state"]=="revoked"
            assert not report["call"]["recording"]["playable"]
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task,return_exceptions=True)
    asyncio.run(run())


def test_authorized_recording_gateway_rejects_other_destinations_and_second_dialog():
    from test_telephony import _request,_response
    from voiceresolve.telephony.codecs import Codec
    from voiceresolve.telephony.inbound import SIPGateway
    from voiceresolve.telephony.probe import DatagramInbox
    from voiceresolve.telephony.sip import HOST,sdp
    from uuid import uuid4
    async def run():
        settings=replace(Settings(),max_call_seconds=20)
        call_id=str(uuid4())
        buffer=recordings.RecordingBuffer(20)
        gateway=SIPGateway(settings,ROUTES,worker_factory(settings,"fake",lambda _:None),
                           expected_call_id=call_id,expected_destination="7001",recorder=buffer)
        await gateway.start()
        loop=asyncio.get_running_loop()
        inbox1,inbox2=DatagramInbox(),DatagramInbox()
        one,_=await loop.create_datagram_endpoint(lambda:inbox1,local_addr=(HOST,0))
        two,_=await loop.create_datagram_endpoint(lambda:inbox2,local_addr=(HOST,0))
        p1,p2=one.get_extra_info("sockname")[1],two.get_extra_info("sockname")[1]
        peer=(HOST,gateway.port)
        try:
            one.sendto(_request(gateway.port,p1,call_id,dial="7002",body=sdp(p1,(Codec.PCMU,))),peer)
            await _response(inbox1,481)
            one.sendto(_request(gateway.port,p1,call_id,dial="7001",body=sdp(p1,(Codec.PCMU,))),peer)
            await _response(inbox1,200)
            two.sendto(_request(gateway.port,p2,call_id,dial="7001",body=sdp(p2,(Codec.PCMU,))),peer)
            await _response(inbox2,481)
            assert len(gateway.dialogs)==1 and buffer.audio() is None
        finally:
            one.close()
            two.close()
            await gateway.close()
    asyncio.run(run())
