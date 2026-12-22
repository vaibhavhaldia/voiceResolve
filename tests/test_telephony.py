"""G.711, RTP/SDP and real loopback inbound SIP regression tests."""

import asyncio
from dataclasses import replace
import math
from pathlib import Path
import struct
from uuid import uuid4

import pytest

from voiceresolve.audio import read_wav
from voiceresolve.config import Settings
from voiceresolve.contracts import Audio
from voiceresolve.telephony.__main__ import codec_roundtrip, worker_factory
from voiceresolve.telephony.codecs import Codec, PACKET_SAMPLES, TelephoneResampler, decode_pcm, encode_pcm
from voiceresolve.telephony.inbound import InboundRoutes, SIPGateway
from voiceresolve.telephony.probe import DatagramInbox, SIPProbe, SIPRejected
from voiceresolve.telephony.rtp import RTPDiscontinuity, RTPPacket, RTPReceiver, RTPSender
from voiceresolve.telephony.sip import HOST, SIPMessage, message, parse_sdp, sdp

ROOT = Path(__file__).resolve().parents[1]
WAV = ROOT / "datasets/voice-en/1.0.0/audio/order-status.wav"


@pytest.mark.parametrize("codec,wire,expected", [
    (Codec.PCMU, b"\xff\x7f\x80\x00", (0, 0, 32124, -32124)),
    (Codec.PCMA, b"\xd5\x55\xaa\x2a", (8, -8, 32256, -32256)),
])
def test_g711_reference_vectors_and_quantization(codec, wire, expected):
    assert struct.unpack("<4h", decode_pcm(wire, codec)) == expected
    assert encode_pcm(struct.pack("<3h", 0, 32767, -32768), codec) == bytes((wire[0], wire[2], wire[3]))
    samples = tuple(int(16000 * math.sin(i * math.tau * 440 / 8000)) for i in range(800))
    reconstructed = struct.unpack("<800h", decode_pcm(encode_pcm(struct.pack("<800h", *samples), codec), codec))
    assert max(abs(a - b) for a, b in zip(samples, reconstructed)) < 600
    with pytest.raises(ValueError, match="Incomplete"):
        encode_pcm(b"\x01", codec)


@pytest.mark.parametrize("codec", list(Codec))
def test_codec_roundtrip_8khz_20ms_and_sample_alignment(codec):
    samples = struct.pack("<1601h", *([2000] * 1601))
    output, report = codec_roundtrip(Audio(samples, 16000), codec)
    assert output.sample_rate == 8000 and output.channels == 1
    assert output.duration_seconds == .12
    assert report["sent_packets"] == report["received_packets"] == 6
    assert report["payload_type"] == codec.value
    assert report["concealed_packets"] == 0
    assert TelephoneResampler().push(struct.pack("<2h", 100, 300)) == struct.pack("<4h", 100, 100, 200, 300)


def test_rtp_header_extensions_padding_and_invalid_packets():
    header = struct.pack("!BBHII", 0xB1, 0x80, 12, 320, 99)
    packet = header + struct.pack("!IHHI", 42, 0xBEDE, 1, 123) + b"abc" + b"\x00\x02"
    parsed = RTPPacket.parse(packet)
    assert parsed == RTPPacket(0, 12, 320, 99, b"abc", True)
    assert RTPPacket.parse(parsed.pack()) == parsed
    for bad in (packet[:13], packet[:-1] + b"\x00", b"\x00" * 12):
        with pytest.raises(ValueError):
            RTPPacket.parse(bad)


def test_rtp_wrap_gap_duplicate_wrong_payload_and_large_discontinuity():
    sender = RTPSender(Codec.PCMU, sequence=65535, timestamp=2**32 - PACKET_SAMPLES, ssrc=10)
    receiver = RTPReceiver(Codec.PCMU)
    expected = encode_pcm(struct.pack("<160h", *([400] * 160)), Codec.PCMU)
    first = sender.packet(expected, marker=True)
    assert len(receiver.accept(first)) == 320
    assert receiver.accept(first) == b""
    lost = sender.packet(expected)
    third = sender.packet(expected)
    recovered = receiver.accept(third)
    assert recovered[:320] == bytes(320) and len(recovered) == 640
    assert receiver.accept(lost) == b""
    assert RTPPacket.parse(third).sequence == 1 and RTPPacket.parse(third).timestamp == 160
    wrong = RTPPacket(8, 2, 320, 10, expected).pack()
    assert receiver.accept(wrong) == b""
    assert receiver.metrics() == {"received_packets": 2, "invalid_packets": 1,
                                  "late_packets": 2, "concealed_packets": 1}
    with pytest.raises(RTPDiscontinuity):
        receiver.accept(RTPPacket(0, 30, 20000, 10, expected).pack())


def test_sdp_negotiation_rejects_unsupported_or_nonlocal_media():
    offer = sdp(12345, (Codec.PCMA, Codec.PCMU))
    assert parse_sdp(offer).codec is Codec.PCMA
    assert parse_sdp(offer, supported=(Codec.PCMU,)).codec is Codec.PCMU
    for bad in (offer.replace(b"127.0.0.1", b"192.0.2.1"),
                offer.replace(b"RTP/AVP", b"RTP/SAVP"),
                offer.replace(b"ptime:20", b"ptime:10"),
                offer.replace(b"8 0", b"96").replace(b"PCMA/8000", b"opus/48000/2"),
                offer.replace(b"8 0", b"8 0 invalid")):
        with pytest.raises(ValueError):
            parse_sdp(bad)
    wrong_static = sdp(12345, (Codec.PCMU,)).replace(b"PCMU/8000", b"PCMA/8000")
    with pytest.raises(ValueError):
        parse_sdp(wrong_static)


def test_routes_reject_invalid_or_duplicate_mapping(tmp_path):
    path = tmp_path / "routes.json"
    path.write_text('{"schema_version":1,"routes":{"7001":"commerce","7001":"fintech"}}')
    with pytest.raises(ValueError, match="Duplicate"):
        InboundRoutes.load(path)
    with pytest.raises(ValueError):
        InboundRoutes({"7001": "../tenant"})
    routes = InboundRoutes.load(ROOT / "config/telephony/inbound-routes.json")
    assert routes.resolve("7001") == "commerce" and routes.resolve("7002") == "fintech"
    assert routes.resolve("9999") is None


def test_sip_declines_duplicate_header_or_bad_length():
    body = sdp(9999, (Codec.PCMU,))
    raw = message("INVITE sip:7001@127.0.0.1 SIP/2.0", {"Content-Type": "application/sdp"}, body)
    assert SIPMessage.parse(raw).body == body
    with pytest.raises(ValueError, match="length"):
        SIPMessage.parse(raw[:-1])
    with pytest.raises(ValueError, match="header"):
        SIPMessage.parse(raw.replace(b"Content-Type:", b"Content-Type: application/sdp\r\nContent-Type:"))


@pytest.mark.parametrize("codec,dial,tenant", [(Codec.PCMU,"7001","commerce"), (Codec.PCMA,"7002","fintech")])
def test_real_loopback_sip_dispatch_vad_shared_runtime_and_bye(codec, dial, tenant):
    async def run():
        settings = replace(Settings(), max_call_seconds=20, live_idle_timeout_seconds=5)
        events = []
        gateway = SIPGateway(settings, InboundRoutes({"7001": "commerce", "7002": "fintech"}),
                             worker_factory(settings, "fake", events.append), events.append)
        await gateway.start()
        try:
            output = await SIPProbe(settings, dial, gateway.port, codec).run(read_wav(WAV))
            assert output.signaling == [100, 200, 200]
            assert output.audio.sample_rate == 8000 and output.audio.duration_seconds == .2
            assert output.received_packets == 10
            await asyncio.sleep(.05)
            assert not gateway.dialogs
            assert {event["tenant_id"] for event in events} == {tenant}
            assert len({event["session_id"] for event in events}) == 1
            assert events[0]["identity_verified"] is False
            assert [e["event"] for e in events if e["event"] in ("vad.endpoint", "turn.started", "turn.completed")] == [
                "vad.endpoint", "turn.started", "turn.completed"]
            assert events[-1]["event"] == "call.ended" and events[-1]["reason"] == "remote_bye"
            assert events[-1]["completed_turns"] == 1
        finally:
            await gateway.close()
    asyncio.run(run())


def _request(port, local_port, call_id, method="INVITE", *, dial="7001", tag=None,
             seq=1, branch="branch1", body=b""):
    headers = {"Via": f"SIP/2.0/UDP {HOST}:{local_port};branch=z9hG4bK{branch}",
               "From": "<sip:unverified-caller@localhost>;tag=from1",
               "To": f"<sip:{dial}@{HOST}:{port}>" + (f";tag={tag}" if tag else ""),
               "Call-ID": call_id, "CSeq": f"{seq} {method}"}
    if body:
        headers["Content-Type"] = "application/sdp"
    return message(f"{method} sip:{dial}@{HOST}:{port} SIP/2.0", headers, body)


async def _response(inbox, code):
    while True:
        data, peer = await inbox.get(2)
        parsed = SIPMessage.parse(data)
        if parsed.status >= 200:
            assert parsed.status == code
            return parsed


def test_inbound_rejections_retransmission_admission_and_dialog_scope():
    async def run():
        settings = replace(Settings(), max_concurrent_sessions=1, max_call_seconds=15,
                           live_idle_timeout_seconds=4)
        events = []
        gateway = SIPGateway(settings, InboundRoutes({"7001": "commerce"}),
                             worker_factory(settings, "fake", events.append), events.append)
        await gateway.start()
        loop = asyncio.get_running_loop()
        inbox1, inbox2 = DatagramInbox(), DatagramInbox()
        sender1, _ = await loop.create_datagram_endpoint(lambda: inbox1, local_addr=(HOST,0))
        sender2, _ = await loop.create_datagram_endpoint(lambda: inbox2, local_addr=(HOST,0))
        source1 = sender1.get_extra_info("sockname")[1]
        source2 = sender2.get_extra_info("sockname")[1]
        call_id = uuid4().hex
        peer = (HOST,gateway.port)
        offer = sdp(source1, (Codec.PCMU,))
        try:
            sender1.sendto(_request(gateway.port, source1, uuid4().hex, dial="9999", body=offer), peer)
            await _response(inbox1, 404)
            sender1.sendto(_request(gateway.port, source1, uuid4().hex,
                                    body=offer.replace(b"127.0.0.1", b"192.0.2.1")), peer)
            await _response(inbox1, 488)
            raw = _request(gateway.port, source1, call_id, body=offer)
            sender1.sendto(raw, peer)
            answer = await _response(inbox1, 200)
            sender1.sendto(raw, peer)
            duplicate = await _response(inbox1, 200)
            assert duplicate.body == answer.body
            assert len([e for e in events if e["event"] == "call.dispatched"]) == 1
            tag = answer.headers["to"].split("tag=")[1]
            sender1.sendto(_request(gateway.port, source1, call_id, "ACK", tag=tag), peer)
            await asyncio.sleep(.04)
            sender2.sendto(_request(gateway.port, source2, uuid4().hex, body=sdp(source2,(Codec.PCMU,))), peer)
            await _response(inbox2, 486)
            # A different UDP peer cannot terminate an established call even with its identifiers.
            sender2.sendto(_request(gateway.port, source2, call_id, "BYE", tag=tag, seq=2), peer)
            await _response(inbox2, 481)
            assert len(gateway.dialogs) == 1
            bye = _request(gateway.port, source1, call_id, "BYE", tag=tag, seq=2)
            sender1.sendto(bye, peer)
            await _response(inbox1, 200)
            await asyncio.sleep(.04)
            assert not gateway.dialogs
            sender1.sendto(bye, peer)
            await _response(inbox1, 200)
            sender1.sendto(raw, peer)
            await _response(inbox1, 481)
            assert len([e for e in events if e["event"] == "call.dispatched"]) == 1
        finally:
            sender1.close()
            sender2.close()
            await gateway.close()
    asyncio.run(run())


def test_inbound_timeout_without_ack_releases_slot():
    async def run():
        settings = replace(Settings(), max_concurrent_sessions=1, max_call_seconds=5,
                           live_idle_timeout_seconds=1)
        events = []
        gateway = SIPGateway(settings, InboundRoutes({"7001":"commerce"}),
                             worker_factory(settings, "fake", events.append), events.append)
        await gateway.start()
        inbox = DatagramInbox()
        sender, _ = await asyncio.get_running_loop().create_datagram_endpoint(lambda: inbox, local_addr=(HOST,0))
        source = sender.get_extra_info("sockname")[1]
        try:
            for _ in range(2):
                sender.sendto(_request(gateway.port, source, uuid4().hex,
                                      body=sdp(source,(Codec.PCMU,))), (HOST,gateway.port))
                await _response(inbox, 200)
                await asyncio.sleep(1.1)
                assert not gateway.dialogs
            assert [e["reason"] for e in events if e["event"] == "call.ended"] == ["ack_timeout","ack_timeout"]
        finally:
            sender.close()
            await gateway.close()
    asyncio.run(run())


def test_cancel_pending_invite_before_media_task_starts_releases_slot():
    async def run():
        settings = replace(Settings(), max_concurrent_sessions=1, max_call_seconds=5)
        events = []
        gateway = SIPGateway(settings, InboundRoutes({"7001":"commerce"}),
                             worker_factory(settings, "fake", events.append), events.append)
        await gateway.start()
        inbox = DatagramInbox()
        sender, _ = await asyncio.get_running_loop().create_datagram_endpoint(lambda: inbox, local_addr=(HOST,0))
        source = sender.get_extra_info("sockname")[1]
        call_id = uuid4().hex
        peer = (HOST, source)
        try:
            invite = _request(gateway.port, source, call_id, body=sdp(source,(Codec.PCMU,)))
            cancel = _request(gateway.port, source, call_id, "CANCEL")
            # Deliver the two messages before yielding to the media-allocation task.
            gateway.datagram_received(invite, peer)
            gateway.datagram_received(cancel, peer)
            codes = [SIPMessage.parse((await inbox.get(2))[0]).status for _ in range(3)]
            assert codes == [100, 200, 487]
            await asyncio.sleep(.02)
            assert not gateway.dialogs
            assert events[-1]["reason"] == "remote_cancel" and events[-1]["completed_turns"] == 0
            gateway.datagram_received(cancel, peer)
            assert (await _response(inbox, 200)).cseq == (1,"CANCEL")
            # A fresh call can immediately take the previously held slot.
            sender.sendto(_request(gateway.port, source, uuid4().hex,
                                   body=sdp(source,(Codec.PCMU,))), (HOST,gateway.port))
            await _response(inbox, 200)
        finally:
            sender.close()
            await gateway.close()
    asyncio.run(run())
