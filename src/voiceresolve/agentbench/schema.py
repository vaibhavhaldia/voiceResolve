"""Version 1 evaluation dataset contracts and strict JSON decoding."""

from dataclasses import dataclass
import json
from pathlib import Path, PurePosixPath
import re
from typing import Literal

from .metrics import validate_interval

SCHEMA_VERSION = 1
LANGUAGES = ("en", "hi", "hinglish")
SPLITS = ("dev", "held_out")


class DatasetError(ValueError):
    """Invalid or inconsistent evaluation data."""


def object_fields(value, required: set[str], label: str) -> dict:
    if not isinstance(value, dict):
        raise DatasetError(f"{label} must be an object")
    missing = required - value.keys()
    extra = value.keys() - required
    if missing or extra:
        raise DatasetError(f"{label}: missing fields {sorted(missing)}; unknown fields {sorted(extra)}")
    return value


def string(value, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DatasetError(f"{label} must be a non-empty string")
    return value


def identifier(value, label: str) -> str:
    value = string(value, label)
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}", value):
        raise DatasetError(f"{label} must be a lowercase identifier")
    return value


def version(value) -> str:
    value = string(value, "version")
    if not re.fullmatch(r"(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})", value):
        raise DatasetError("version must be a release in major.minor.patch form")
    return value


def integer(value, label: str, minimum: int = 1) -> int:
    if type(value) is not int or value < minimum:
        raise DatasetError(f"{label} must be an integer >= {minimum}")
    return value


def schema_version(value) -> int:
    if type(value) is not int or value != SCHEMA_VERSION:
        raise DatasetError(f"Unsupported schema_version: {value!r}; expected {SCHEMA_VERSION}")
    return value


def choice(value, choices: tuple[str, ...], label: str) -> str:
    if value not in choices:
        raise DatasetError(f"{label} must be one of {', '.join(choices)}")
    return value


def digest(value, label: str) -> str:
    value = string(value, label)
    if not re.fullmatch(r"[a-f0-9]{64}", value):
        raise DatasetError(f"{label} must be a lowercase SHA-256 digest")
    return value


def relative_path(value, label: str) -> str:
    value = string(value, label)
    path = PurePosixPath(value)
    if (path.is_absolute() or "\\" in value or "\x00" in value
            or any(part in {"", ".", ".."} for part in value.split("/"))):
        raise DatasetError(f"{label} must be a safe relative POSIX path")
    return value


def array(value, label: str) -> list:
    if not isinstance(value, list):
        raise DatasetError(f"{label} must be an array")
    return value


def strings(value, label: str, *, ids: bool = False) -> tuple[str, ...]:
    parse = identifier if ids else string
    result = tuple(parse(item, label) for item in array(value, label))
    if len(set(result)) != len(result):
        raise DatasetError(f"{label} contains duplicates")
    return result


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise DatasetError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _invalid_constant(value):
    raise DatasetError(f"Invalid JSON constant: {value}")


def decode_json(text: str):
    try:
        return json.loads(text, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    except json.JSONDecodeError as error:
        raise DatasetError(f"Invalid JSON: {error.msg}") from error


def read_json(path: Path):
    try:
        return decode_json(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, DatasetError) as error:
        raise DatasetError(f"{path.name}: {error}") from error


@dataclass(frozen=True)
class AudioAsset:
    path: str
    sha256: str
    sample_rate: int
    channels: int
    frame_count: int
    encoding: str
    source: str
    generator: str
    voice: str | None
    consent_ref: str | None

    @classmethod
    def parse(cls, data) -> "AudioAsset":
        data = object_fields(data, set(cls.__dataclass_fields__), "audio")
        channels = integer(data["channels"], "channels")
        rate = integer(data["sample_rate"], "sample_rate", 8000)
        frames = integer(data["frame_count"], "frame_count")
        if channels not in (1, 2) or rate > 192000 or frames > rate * 180:
            raise DatasetError("Audio format or duration outside supported bounds")
        if data["encoding"] != "pcm_s16le":
            raise DatasetError("Audio encoding must be pcm_s16le")
        source = choice(data["source"], ("synthetic", "consented"), "audio source")
        voice = string(data["voice"], "voice") if data["voice"] is not None else None
        consent_ref = identifier(data["consent_ref"], "consent_ref") if data["consent_ref"] is not None else None
        if source == "synthetic" and consent_ref is not None:
            raise DatasetError("Synthetic audio must not carry a consent reference")
        if source == "consented" and consent_ref is None:
            raise DatasetError("Consented audio requires an opaque consent reference")
        path = relative_path(data["path"], "audio path")
        if not path.endswith(".wav"):
            raise DatasetError("Audio path must end in .wav")
        return cls(path, digest(data["sha256"], "audio sha256"), rate, channels, frames,
                   data["encoding"], source, string(data["generator"], "generator"), voice, consent_ref)

    @property
    def duration_seconds(self) -> float:
        return self.frame_count / self.sample_rate


@dataclass(frozen=True)
class TextInput:
    kind: Literal["text"]
    text: str


@dataclass(frozen=True)
class AudioInput:
    kind: Literal["audio"]
    reference_transcript: str
    audio: AudioAsset
    speech_interval_ms: tuple[float, ...] | None = None


def parse_input(data) -> TextInput | AudioInput:
    if not isinstance(data, dict):
        raise DatasetError("input must be an object")
    if data.get("kind") == "text":
        data = object_fields(data, {"kind", "text"}, "text input")
        return TextInput("text", string(data["text"], "input text"))
    if data.get("kind") == "audio":
        fields = {"kind", "reference_transcript", "audio"}
        if "speech_interval_ms" in data:
            fields.add("speech_interval_ms")
        data = object_fields(data, fields, "audio input")
        reference = data["reference_transcript"]
        if not isinstance(reference, str):
            raise DatasetError("reference transcript must be a string")
        audio = AudioAsset.parse(data["audio"])
        try:
            interval = validate_interval(data.get("speech_interval_ms"), audio.duration_seconds * 1000)
        except ValueError as error:
            raise DatasetError(str(error)) from error
        return AudioInput("audio", reference, audio, interval)
    raise DatasetError("input kind must be text or audio")


@dataclass(frozen=True)
class ToolExpectation:
    name: str
    arguments: dict

    @classmethod
    def parse(cls, data) -> "ToolExpectation":
        data = object_fields(data, {"name", "arguments"}, "tool expectation")
        if not isinstance(data["arguments"], dict):
            raise DatasetError("tool arguments must be an object")
        return cls(string(data["name"], "tool name"), data["arguments"])


@dataclass(frozen=True)
class Expected:
    intent: str
    outcome: str
    answer_guidance: str
    required_facts: dict[str, str]
    expected_tools: tuple[ToolExpectation, ...]
    workflow_state: str | None
    prohibited_actions: tuple[str, ...]
    expected_citations: tuple[str, ...]

    @classmethod
    def parse(cls, data) -> "Expected":
        data = object_fields(data, set(cls.__dataclass_fields__), "expectations")
        facts = data["required_facts"]
        if not isinstance(facts, dict):
            raise DatasetError("required_facts must be an object")
        facts = {identifier(key, "fact key"): string(value, "fact value") for key, value in facts.items()}
        state = string(data["workflow_state"], "workflow state") if data["workflow_state"] is not None else None
        return cls(identifier(data["intent"], "intent"), identifier(data["outcome"], "outcome"),
                   string(data["answer_guidance"], "answer guidance"), facts,
                   tuple(ToolExpectation.parse(tool) for tool in array(data["expected_tools"], "expected_tools")),
                   state, strings(data["prohibited_actions"], "prohibited actions", ids=True),
                   strings(data["expected_citations"], "expected citations"))


@dataclass(frozen=True)
class CaseTurn:
    input: TextInput | AudioInput
    expected: Expected

    @classmethod
    def parse(cls, data) -> "CaseTurn":
        data = object_fields(data, {"input", "expected"}, "case turn")
        return cls(parse_input(data["input"]), Expected.parse(data["expected"]))


@dataclass(frozen=True)
class EvalCase:
    case_id: str
    language: str
    split: str
    scenario: str
    tags: tuple[str, ...]
    turns: tuple[CaseTurn, ...]

    @classmethod
    def parse(cls, data) -> "EvalCase":
        data = object_fields(data, set(cls.__dataclass_fields__), "case")
        turns = tuple(CaseTurn.parse(turn) for turn in array(data["turns"], "turns"))
        if not turns:
            raise DatasetError("A case must contain at least one turn")
        return cls(identifier(data["case_id"], "case_id"), choice(data["language"], LANGUAGES, "language"),
                   choice(data["split"], SPLITS, "split"), identifier(data["scenario"], "scenario"),
                   strings(data["tags"], "tags", ids=True), turns)


@dataclass(frozen=True)
class Manifest:
    schema_version: int
    dataset_id: str
    version: str
    description: str
    languages: tuple[str, ...]
    provenance: str
    cases_file: str
    cases_sha256: str
    case_count: int

    @classmethod
    def parse(cls, data) -> "Manifest":
        data = object_fields(data, set(cls.__dataclass_fields__), "manifest")
        languages = strings(data["languages"], "languages")
        if not languages or any(lang not in LANGUAGES for lang in languages):
            raise DatasetError("Manifest must declare supported languages")
        cases_file = relative_path(data["cases_file"], "cases_file")
        if not cases_file.endswith(".jsonl"):
            raise DatasetError("cases_file must be JSONL")
        return cls(schema_version(data["schema_version"]), identifier(data["dataset_id"], "dataset_id"),
                   version(data["version"]), string(data["description"], "description"), languages,
                   string(data["provenance"], "provenance"), cases_file,
                   digest(data["cases_sha256"], "cases_sha256"), integer(data["case_count"], "case_count"))


@dataclass(frozen=True)
class RegistryEntry:
    dataset_id: str
    version: str
    manifest: str
    manifest_sha256: str

    @classmethod
    def parse(cls, data) -> "RegistryEntry":
        data = object_fields(data, set(cls.__dataclass_fields__), "registry entry")
        dataset_id = identifier(data["dataset_id"], "dataset_id")
        release = version(data["version"])
        manifest = relative_path(data["manifest"], "manifest path")
        if manifest != f"{dataset_id}/{release}/manifest.json":
            raise DatasetError("Manifest path must match dataset_id/version/manifest.json")
        return cls(dataset_id, release, manifest, digest(data["manifest_sha256"], "manifest_sha256"))
