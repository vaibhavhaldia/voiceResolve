import json
from collections import Counter
from pathlib import Path

import pytest

from voiceresolve.agentbench.registry import DatasetRegistry, sha256_file
from voiceresolve.agentbench.schema import AudioInput, DatasetError, EvalCase, TextInput, decode_json
from voiceresolve.audio import write_wav
from voiceresolve.contracts import Audio


def expectation():
    return {
        "intent": "order_status", "outcome": "ask_for_reference",
        "answer_guidance": "Request a reference without inventing a status.",
        "required_facts": {}, "expected_tools": [], "workflow_state": None,
        "prohibited_actions": ["fabricate_record_status"], "expected_citations": [],
    }


def text_case(case_id="text-first", scenario="order-query", split="dev"):
    return {
        "case_id": case_id, "language": "en", "split": split, "scenario": scenario,
        "tags": ["synthetic_text"],
        "turns": [{"input": {"kind": "text", "text": "Where is my order?"}, "expected": expectation()}],
    }


def audio_case(directory, case_id="audio-first", scenario="refund-query", split="held_out"):
    path = directory / "audio/sample.wav"
    path.parent.mkdir(parents=True, exist_ok=True)
    write_wav(path, Audio(b"\x01\x00" * 1600, 16000))
    case = text_case(case_id, scenario, split)
    case["turns"][0]["input"] = {
        "kind": "audio", "reference_transcript": "Refund status",
        "audio": {
            "path": "audio/sample.wav", "sha256": sha256_file(path), "sample_rate": 16000,
            "channels": 1, "frame_count": 1600, "encoding": "pcm_s16le",
            "source": "synthetic", "generator": "test fixture", "voice": "test voice", "consent_ref": None,
        },
    }
    return case


def release(root, release_version="1.0.0", cases=None, dataset_id="test-voice"):
    directory = root / dataset_id / release_version
    directory.mkdir(parents=True, exist_ok=True)
    cases = cases if cases is not None else [text_case(), audio_case(directory)]
    path = directory / "cases.jsonl"
    path.write_text("\n".join(json.dumps(case, ensure_ascii=False) for case in cases) + "\n", encoding="utf-8")
    manifest_path = directory / "manifest.json"
    manifest_path.write_text(json.dumps({
        "schema_version": 1, "dataset_id": dataset_id, "version": release_version,
        "description": "Test fixture", "languages": ["en"], "provenance": "Synthetic test",
        "cases_file": "cases.jsonl", "cases_sha256": sha256_file(path), "case_count": len(cases),
    }), encoding="utf-8")
    return manifest_path


def test_register_version_resolution_and_idempotence(tmp_path):
    registry = DatasetRegistry(tmp_path)
    one = release(tmp_path, "1.0.9")
    entry1 = registry.register(one)
    assert registry.register(one) == entry1
    original_registry = registry.path.read_bytes()
    assert registry.register(one) == entry1
    assert registry.path.read_bytes() == original_registry
    two = release(tmp_path, "1.0.10")
    entry2 = registry.register(two)
    assert registry.resolve("test-voice") == entry2
    assert registry.resolve("test-voice", "1.0.9") == entry1
    assert registry.load("test-voice").summary()["inputs"] == {"text": 1, "audio": 1}
    assert len(registry.validate_all()) == 2


def test_immutable_release_and_failed_registration_does_not_replace_registry(tmp_path):
    registry = DatasetRegistry(tmp_path)
    manifest = release(tmp_path)
    registry.register(manifest)
    before = registry.path.read_bytes()
    data = json.loads(manifest.read_text())
    data["description"] = "Changed"
    manifest.write_text(json.dumps(data))
    with pytest.raises(DatasetError, match="immutable"):
        registry.register(manifest)
    assert registry.path.read_bytes() == before
    with pytest.raises(DatasetError, match="Manifest checksum"):
        registry.load("test-voice")


@pytest.mark.parametrize("change,match", [
    (lambda case: case.update(extra=True), "unknown fields"),
    (lambda case: case.pop("language"), "missing fields"),
    (lambda case: case.update(language="fr"), "language"),
    (lambda case: case.update(split="train"), "split"),
    (lambda case: case.update(turns=[]), "at least one turn"),
    (lambda case: case.update(case_id="../outside"), "identifier"),
    (lambda case: case["turns"][0]["expected"].update(expected_tools="oops"), "array"),
    (lambda case: case["turns"][0]["input"].update(text=" "), "non-empty string"),
])
def test_invalid_case_schema(change, match):
    case = text_case()
    change(case)
    with pytest.raises(DatasetError, match=match):
        EvalCase.parse(case)


def test_tool_state_citation_and_context_schema():
    case = text_case()
    labels = expectation()
    labels.update(expected_tools=[{"name": "lookup_order", "arguments": {"reference": "VR-TEST"}}],
                  workflow_state="order_found", expected_citations=["synthetic-policy-section-1"],
                  required_facts={"order_reference": "VR-TEST"})
    case["turns"].append({"input": {"kind": "text", "text": "Check VR-TEST"}, "expected": labels})
    parsed = EvalCase.parse(case)
    assert isinstance(parsed.turns[0].input, TextInput)
    assert parsed.turns[1].expected.expected_tools[0].arguments == {"reference": "VR-TEST"}
    assert parsed.turns[1].expected.workflow_state == "order_found"
    assert parsed.turns[1].expected.expected_citations == ("synthetic-policy-section-1",)


@pytest.mark.parametrize("document", ['{"a": 1, "a": 2}', '{"a": NaN}', '{"a":Infinity}'])
def test_reject_ambiguous_json(document):
    with pytest.raises(DatasetError):
        decode_json(document)


def test_cases_and_audio_integrity(tmp_path):
    registry = DatasetRegistry(tmp_path)
    manifest = release(tmp_path)
    registry.register(manifest)
    dataset = registry.load("test-voice")
    asset = dataset.cases[1].turns[0].input
    assert isinstance(asset, AudioInput)
    path = dataset.audio_path(asset)
    original = path.read_bytes()
    path.write_bytes(original + b"tampered")
    with pytest.raises(DatasetError, match="Audio checksum"):
        registry.load("test-voice")
    path.write_bytes(original)
    cases_path = manifest.parent / "cases.jsonl"
    cases_path.write_text(cases_path.read_text() + "\n")
    with pytest.raises(DatasetError, match="Cases checksum"):
        registry.load("test-voice")


def test_audio_metadata_validated_even_when_checksum_valid(tmp_path):
    directory = tmp_path / "test-voice" / "1.0.0"
    case = audio_case(directory)
    case["turns"][0]["input"]["audio"]["frame_count"] = 1700
    manifest = release(tmp_path, cases=[case])
    registry = DatasetRegistry(tmp_path)
    with pytest.raises(DatasetError, match="Audio metadata mismatch"):
        registry.register(manifest)
    assert not registry.path.exists()


@pytest.mark.parametrize("bad", ["../outside.wav", "/tmp/outside.wav", "audio/../sample.wav", "audio\\sample.wav"])
def test_audio_paths_are_relative_and_safe(tmp_path, bad):
    directory = tmp_path / "test-voice" / "1.0.0"
    case = audio_case(directory)
    case["turns"][0]["input"]["audio"]["path"] = bad
    with pytest.raises(DatasetError, match="safe relative"):
        EvalCase.parse(case)


def test_symlink_cannot_escape_asset_version(tmp_path):
    root = tmp_path / "datasets"
    directory = root / "test-voice" / "1.0.0"
    case = audio_case(directory)
    original = directory / "audio/sample.wav"
    outside = tmp_path / "outside.wav"
    original.rename(outside)
    original.symlink_to(outside)
    manifest = release(root, cases=[case])
    with pytest.raises(DatasetError, match="escapes dataset root"):
        DatasetRegistry(root).register(manifest)


def test_duplicate_ids_and_split_leakage_rejected(tmp_path):
    registry = DatasetRegistry(tmp_path)
    with pytest.raises(DatasetError, match="Duplicate case"):
        registry.register(release(tmp_path, cases=[text_case(), text_case()]))
    with pytest.raises(DatasetError, match="crosses .*splits"):
        registry.register(release(tmp_path, "1.0.1", cases=[
            text_case("first", "shared", "dev"), text_case("second", "shared", "held_out"),
        ]))


def test_identical_audio_cannot_cross_splits_or_registered_datasets(tmp_path):
    registry = DatasetRegistry(tmp_path)
    directory = tmp_path / "test-voice" / "1.0.0"
    first = audio_case(directory, "first", "one", "dev")
    second = audio_case(directory, "second", "two", "held_out")
    with pytest.raises(DatasetError, match="Identical audio"):
        registry.register(release(tmp_path, cases=[first, second]))
    registry.register(release(tmp_path, "1.0.1", cases=[text_case("first", "shared", "dev")]))
    before = registry.path.read_bytes()
    with pytest.raises(DatasetError, match="Scenario crosses"):
        registry.register(release(tmp_path, cases=[text_case("second", "shared", "held_out")], dataset_id="another"))
    assert registry.path.read_bytes() == before


def test_unknown_schema_version_rejected(tmp_path):
    manifest = release(tmp_path)
    data = json.loads(manifest.read_text())
    data["schema_version"] = 2
    manifest.write_text(json.dumps(data))
    with pytest.raises(DatasetError, match="Unsupported schema_version"):
        DatasetRegistry(tmp_path).register(manifest)


def test_acceptance_registry_cli(tmp_path, monkeypatch, capsys):
    import sys
    from voiceresolve.agentbench.__main__ import main

    registry = DatasetRegistry(tmp_path)
    registry.register(release(tmp_path))
    prefix = ["agentbench", "--root", str(tmp_path)]
    monkeypatch.setattr(sys, "argv", [*prefix, "validate"])
    main()
    assert json.loads(capsys.readouterr().out)["valid"] is True
    monkeypatch.setattr(sys, "argv", [*prefix, "show", "test-voice", "--version", "1.0.0", "--split", "held_out"])
    main()
    output = json.loads(capsys.readouterr().out)
    assert output["selected_cases"] == 1
    assert output["items"][0]["case_id"] == "audio-first"
    monkeypatch.setattr(sys, "argv", [*prefix, "show", "test-voice", "--case", "missing"])
    with pytest.raises(SystemExit, match="Unknown case"):
        main()


def test_shipped_multilingual_datasets_and_independent_held_out_scenarios():
    root = Path(__file__).resolve().parents[1] / "datasets"
    datasets = DatasetRegistry(root).validate_all()
    assert {dataset.manifest.dataset_id for dataset in datasets} == {"voice-en", "voice-hi", "voice-hinglish"}
    scenarios_by_language = {}
    for dataset in datasets:
        summary = dataset.summary()
        assert summary["cases"] == 24
        assert summary["inputs"] == {"audio": 20, "text": 8}
        assert summary["splits"] == {"dev": 19, "held_out": 5}
        assert summary["multi_turn_cases"] == 3
        scenarios_by_language[dataset.manifest.languages[0]] = {(case.scenario, case.split) for case in dataset.cases}
        for case in dataset.cases:
            for turn in case.turns:
                assert turn.expected.answer_guidance
                assert "fabricate_record_status" in turn.expected.prohibited_actions
                assert not turn.expected.expected_tools  # Actual business tools arrive in Phase 4.
                if isinstance(turn.input, AudioInput):
                    assert turn.input.audio.source == "synthetic"
                    assert turn.input.audio.sample_rate == 16000
                    assert turn.input.audio.channels == 1
    assert len({frozenset(s) for s in scenarios_by_language.values()}) == 1


def test_batch_registration_is_atomic(tmp_path):
    registry = DatasetRegistry(tmp_path)
    existing = release(tmp_path, cases=[text_case("existing", "shared", "dev")])
    registry.register(existing)
    before = registry.path.read_bytes()
    good = release(tmp_path, dataset_id="new-good", cases=[text_case("good", "new", "dev")])
    bad = release(tmp_path, dataset_id="new-bad", cases=[text_case("bad", "shared", "held_out")])
    with pytest.raises(DatasetError, match="Scenario crosses"):
        registry.register_many((good, bad))
    assert registry.path.read_bytes() == before
    entries = registry.register_many((good,))
    assert entries[0].dataset_id == "new-good"
    assert len(registry.entries()) == 2


def test_audio_schema_allows_synthetic_non_speech_and_qualified_tool_names(tmp_path):
    directory = tmp_path / "test-voice" / "1.0.0"
    case = audio_case(directory)
    turn = case["turns"][0]
    turn["input"]["reference_transcript"] = ""
    turn["input"]["audio"]["voice"] = None
    turn["input"]["audio"]["generator"] = "synthetic noise generator"
    turn["expected"]["outcome"] = "no_speech"
    turn["expected"]["expected_tools"] = [{"name": "orders.lookup", "arguments": {}}]
    parsed = EvalCase.parse(case)
    assert parsed.turns[0].input.reference_transcript == ""
    assert parsed.turns[0].input.audio.voice is None
    assert parsed.turns[0].expected.expected_tools[0].name == "orders.lookup"
