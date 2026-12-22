import asyncio
from dataclasses import replace
from pathlib import Path

import pytest

from voiceresolve.agentbench.metrics import aggregate_metrics, transcript_metrics, vad_metrics
from voiceresolve.agentbench.registry import DatasetRegistry
from voiceresolve.agentbench.replay import Replay
from voiceresolve.agentbench.schema import AudioInput, DatasetError, EvalCase
from voiceresolve.config import Settings
from voiceresolve.contracts import Audio
from voiceresolve.live.rooms import LiveSettings
from test_agentbench import audio_case


ROOT = Path(__file__).resolve().parents[1] / "datasets"


def test_multilingual_transcript_scoring():
    score = transcript_metrics("REFUND, की राशि १२३।", "refund की राशि 123")
    assert score["wer"]["rate"] == score["cer"]["rate"] == 0
    assert transcript_metrics("कितना", "कतना")["cer"]["deletions"] == 1
    score = transcript_metrics("refund is pending", "order pending today now")
    assert score["wer"]["reference_units"] == 3
    assert sum(score["wer"][key] for key in ("substitutions", "insertions", "deletions")) == 4
    assert transcript_metrics("refund", "refund please now")["wer"]["rate"] == 2
    assert transcript_metrics("refund", "रिफंड")["wer"]["rate"] == 1


def test_empty_and_micro_averaged_transcripts():
    empty = transcript_metrics("", "hello world")
    deleted = transcript_metrics("one two three", "")
    assert empty["wer"]["rate"] is None and empty["wer"]["insertions"] == 2
    assert deleted["wer"]["rate"] == 1
    totals = aggregate_metrics([{"transcript_metrics": empty}, {"transcript_metrics": deleted}, {}])
    assert totals["wer"]["rate"] == pytest.approx(5 / 3)
    assert totals["transcript_samples"] == 2
    assert totals["vad_overlap"] is None


def test_vad_annotation_overlap_and_endpoint_delay():
    result = vad_metrics(2000, (500, 1300), start_ms=400, end_ms=1200, endpoint_ms=1500,
                         reason="silence")
    assert result["overlap"] == {"tp_ms": 700, "fp_ms": 100, "fn_ms": 100, "tn_ms": 1100,
                                  "precision": .875, "recall": .875, "f1": .875}
    assert result["speech_start_error_ms"] == result["speech_end_error_ms"] == -100
    assert result["endpoint_delay_ms"] == 200 and result["observed_hangover_ms"] == 300
    early = vad_metrics(2000, (100, 1500), start_ms=100, end_ms=1000, endpoint_ms=1200)
    assert early["endpoint_delay_ms"] == -300
    assert vad_metrics(2000, None, start_ms=50, end_ms=100, endpoint_ms=150)["overlap"] is None
    false_negative = vad_metrics(2000, (500, 1300), reason="track_end")
    assert false_negative["overlap"]["fn_ms"] == 800
    assert false_negative["overlap"]["recall"] == 0
    silence = vad_metrics(2000, [], reason="track_end")
    assert silence["overlap"]["tn_ms"] == 2000
    false_positive = vad_metrics(2000, [], start_ms=20, end_ms=200, endpoint_ms=300)
    assert false_positive["overlap"]["fp_ms"] == 180
    aggregate = aggregate_metrics([{"vad_metrics": result}, {"vad_metrics": silence},
                                   {"vad_metrics": false_negative}])
    assert aggregate["vad_annotated_samples"] == 3
    assert aggregate["vad_overlap"]["recall"] == pytest.approx(700 / 1600)


def test_optional_dataset_boundary_annotation(tmp_path):
    case = audio_case(tmp_path)
    item = case["turns"][0]["input"]
    assert EvalCase.parse(case).turns[0].input.speech_interval_ms is None
    item["speech_interval_ms"] = [10, 80]
    assert EvalCase.parse(case).turns[0].input.speech_interval_ms == (10, 80)
    item["speech_interval_ms"] = []
    assert EvalCase.parse(case).turns[0].input.speech_interval_ms == ()
    item["speech_interval_ms"] = [20, 101]
    with pytest.raises(DatasetError, match="speech_interval_ms"):
        EvalCase.parse(case)


def test_actual_offline_vad_and_multiturn_context_isolation():
    dataset = DatasetRegistry(ROOT).load("voice-en")
    speech = dataset.cases[0]
    context = next(case for case in dataset.cases if len(case.turns) > 1)
    another = next(case for case in dataset.cases if case is not context and len(case.turns) > 1)
    report = asyncio.run(Replay(Settings(), "fake", "offline").run(dataset, [speech, context, another]))
    assert report["transcript_quality_measured"] is False
    items = report["items"]
    turn = items[0]["turns"][0]
    assert turn["status"] == "completed" and turn["vad_metrics"]["detected"]
    assert turn["transcript_metrics"]["wer"]["rate"] == 0
    assert turn["vad_metrics"]["overlap"] is None
    assert items[1]["turns"][0]["reply"] == items[2]["turns"][0]["reply"]
    assert items[1]["turns"][1]["reply"] == "Simulated reply for user turn 2."
    assert items[1]["session_id"] != items[2]["session_id"]
    assert report["metrics"]["transcript_samples"] == 1


def test_real_silence_vad_and_no_speech_before_provider(monkeypatch):
    dataset = DatasetRegistry(ROOT).load("voice-en")
    case = dataset.cases[0]
    item = case.turns[0].input
    assert isinstance(item, AudioInput)
    labeled = replace(item, speech_interval_ms=(), reference_transcript="")
    silent = replace(case, turns=(replace(case.turns[0], input=labeled),))
    monkeypatch.setattr("voiceresolve.agentbench.replay.read_wav",
                        lambda _, **kwargs: Audio(bytes(item.audio.frame_count * 2), 16000))
    report = asyncio.run(Replay(Settings(), "fake", "offline").run(dataset, [silent]))
    turn = report["items"][0]["turns"][0]
    assert turn["status"] == "no_speech"
    assert turn["reply"] is None and turn["transcript"] == ""
    assert turn["vad_metrics"]["overlap"]["fp_ms"] == 0
    assert turn["vad_metrics"]["overlap"]["tn_ms"] == pytest.approx(item.audio.duration_seconds * 1000)


def test_downstream_failure_retains_transcript():
    dataset = DatasetRegistry(ROOT).load("voice-en")
    replay = Replay(Settings(), "fake", "offline")

    class FailingLLM:
        async def generate(self, messages, turn):
            raise RuntimeError("model unavailable")

    replay.llm = FailingLLM()
    turn = asyncio.run(replay.run_case(dataset, dataset.cases[0]))["turns"][0]
    assert turn["status"] == "failed"
    assert turn["error_type"] == "RuntimeError"
    assert turn["transcript_metrics"]["wer"]["rate"] == 0
    assert turn["vad_metrics"]["detected"]


def test_webrtc_adapter_dispatch_and_text_skip(monkeypatch):
    dataset = DatasetRegistry(ROOT).load("voice-en")
    speech = dataset.cases[0]
    text = next(case for case in dataset.cases if len(case.turns) > 1)
    replay = Replay(Settings(), "fake", "webrtc", LiveSettings("ws://127.0.0.1:7880", "key", "secret"))

    async def fake_transport(scope, audio, stt, events):
        from voiceresolve.contracts import Event, VoiceReply
        from voiceresolve.live.vad import detect_endpoint
        endpoint = detect_endpoint(audio, replay.settings)
        turn = scope.session.new_turn()
        for name, offset in (("vad.speech_started", endpoint.speech_start_ms),
                             ("vad.speech_ended", endpoint.speech_end_ms),
                             ("vad.endpoint", endpoint.endpoint_ms)):
            events.append(Event(turn, name, audio_offset_ms=offset, reason=endpoint.reason))
        transcript = await stt.transcribe(endpoint.audio, turn)
        return VoiceReply(turn, transcript, "Reply", Audio(bytes(3200), 16000)), 100

    monkeypatch.setattr(replay, "webrtc_audio", fake_transport)
    report = asyncio.run(replay.run(dataset, [speech, text]))
    assert report["items"][0]["turns"][0]["received_audio_ms"] == 100
    assert all(turn["status"] == "skipped" for turn in report["items"][1]["turns"])
    assert report["audio_timeline"] == "received_media"


def test_replay_cli_output_and_split_selection(tmp_path, monkeypatch, capsys):
    import json
    import sys
    from voiceresolve.agentbench.__main__ import main

    output = tmp_path / "results.json"
    prefix = ["agentbench", "--root", str(ROOT)]
    monkeypatch.setattr(sys, "argv", [
        *prefix, "replay", "voice-en", "--case", "en-memory-order-reference", "--output", str(output),
    ])
    main()
    report = json.loads(capsys.readouterr().out)
    assert json.loads(output.read_text()) == report
    assert report["statuses"] == {"completed": 3}
    assert report["transcript_quality_measured"] is False
    monkeypatch.setattr(sys, "argv", [
        *prefix, "replay", "voice-en", "--case", "en-memory-order-reference", "--split", "held_out",
    ])
    with pytest.raises(SystemExit, match="No cases match"):
        main()
