"""Versioned dataset registry with checksum verification and immutable releases."""

from collections import Counter
from dataclasses import asdict, dataclass
import fcntl
import hashlib
import json
import os
from pathlib import Path
import tempfile

from ..audio import read_wav
from .schema import (
    AudioInput, DatasetError, EvalCase, Manifest, RegistryEntry, SCHEMA_VERSION,
    array, decode_json, object_fields, read_json, schema_version, version,
)


def sha256_file(path: Path) -> str:
    try:
        with path.open("rb") as source:
            return hashlib.file_digest(source, "sha256").hexdigest()
    except OSError as error:
        raise DatasetError(f"Cannot read {path.name}: {error}") from error


def within(root: Path, relative: str) -> Path:
    root = root.resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise DatasetError(f"Path escapes dataset root: {relative}")
    return path


@dataclass(frozen=True)
class Dataset:
    manifest: Manifest
    manifest_path: Path
    cases: tuple[EvalCase, ...]

    def summary(self) -> dict:
        languages = Counter(case.language for case in self.cases)
        splits = Counter(case.split for case in self.cases)
        inputs = Counter(turn.input.kind for case in self.cases for turn in case.turns)
        return {
            "dataset_id": self.manifest.dataset_id,
            "version": self.manifest.version,
            "schema_version": self.manifest.schema_version,
            "cases": len(self.cases),
            "languages": dict(languages),
            "splits": dict(splits),
            "inputs": dict(inputs),
            "multi_turn_cases": sum(len(case.turns) > 1 for case in self.cases),
        }

    def audio_path(self, item: AudioInput) -> Path:
        return within(self.manifest_path.parent, item.audio.path)


def load_dataset(root: Path, entry: RegistryEntry) -> Dataset:
    path = within(root, entry.manifest)
    if sha256_file(path) != entry.manifest_sha256:
        raise DatasetError(f"Manifest checksum mismatch: {entry.manifest}")
    manifest = Manifest.parse(read_json(path))
    if (manifest.dataset_id, manifest.version) != (entry.dataset_id, entry.version):
        raise DatasetError("Manifest ID/version differs from the registered release")
    cases_path = within(path.parent, manifest.cases_file)
    if sha256_file(cases_path) != manifest.cases_sha256:
        raise DatasetError("Cases checksum mismatch")
    cases = []
    seen = set()
    try:
        with cases_path.open(encoding="utf-8") as source:
            for line_number, line in enumerate(source, 1):
                if not line.strip():
                    raise DatasetError(f"{cases_path.name}:{line_number}: blank case")
                try:
                    case = EvalCase.parse(decode_json(line))
                    if case.case_id in seen:
                        raise DatasetError(f"Duplicate case ID: {case.case_id}")
                    if case.language not in manifest.languages:
                        raise DatasetError("Case language was not declared by manifest")
                    seen.add(case.case_id)
                    cases.append(case)
                except DatasetError as error:
                    raise DatasetError(f"{cases_path.name}:{line_number}: {error}") from error
    except (OSError, UnicodeError) as error:
        raise DatasetError(f"Cannot read cases: {error}") from error
    if len(cases) != manifest.case_count:
        raise DatasetError("Case count does not match manifest")
    if {case.language for case in cases} != set(manifest.languages):
        raise DatasetError("Declared languages do not match the case languages")

    dataset = Dataset(manifest, path, tuple(cases))
    scenario_splits: dict[str, str] = {}
    asset_splits: dict[str, str] = {}
    for case in dataset.cases:
        if scenario_splits.setdefault(case.scenario, case.split) != case.split:
            raise DatasetError(f"Scenario crosses development and held-out splits: {case.scenario}")
        for turn in case.turns:
            if not isinstance(turn.input, AudioInput):
                continue
            asset = turn.input.audio
            if asset_splits.setdefault(asset.sha256, case.split) != case.split:
                raise DatasetError(f"Identical audio crosses dataset splits: {asset.path}")
            audio_path = dataset.audio_path(turn.input)
            if sha256_file(audio_path) != asset.sha256:
                raise DatasetError(f"Audio checksum mismatch: {asset.path}")
            try:
                audio = read_wav(audio_path)
            except (OSError, ValueError) as error:
                raise DatasetError(f"Invalid audio {asset.path}: {error}") from error
            metadata = (audio.sample_rate, audio.channels, len(audio.pcm) // (2 * audio.channels))
            if metadata != (asset.sample_rate, asset.channels, asset.frame_count):
                raise DatasetError(f"Audio metadata mismatch: {asset.path}")
    return dataset


class DatasetRegistry:
    def __init__(self, root: Path = Path("datasets")) -> None:
        self.root = root.resolve()
        self.path = self.root / "registry.json"

    def entries(self) -> tuple[RegistryEntry, ...]:
        data = object_fields(read_json(self.path), {"schema_version", "datasets"}, "registry")
        schema_version(data["schema_version"])
        entries = tuple(RegistryEntry.parse(item) for item in array(data["datasets"], "datasets"))
        keys = [(entry.dataset_id, entry.version) for entry in entries]
        if len(keys) != len(set(keys)):
            raise DatasetError("Duplicate registry release")
        return tuple(sorted(entries, key=lambda entry: (entry.dataset_id, _release_key(entry.version))))

    def resolve(self, dataset_id: str, release: str | None = None) -> RegistryEntry:
        if release is not None:
            version(release)
        matches = [item for item in self.entries() if item.dataset_id == dataset_id
                   and (release is None or item.version == release)]
        if not matches:
            raise DatasetError(f"Unknown dataset release: {dataset_id}" + (f"@{release}" if release else ""))
        return matches[-1]

    def load(self, dataset_id: str, release: str | None = None) -> Dataset:
        return load_dataset(self.root, self.resolve(dataset_id, release))

    def validate_all(self) -> tuple[Dataset, ...]:
        datasets = tuple(load_dataset(self.root, entry) for entry in self.entries())
        # Translated versions of the same scenario must stay in the same split.
        scenario_splits: dict[str, str] = {}
        asset_splits: dict[str, str] = {}
        for dataset in datasets:
            for case in dataset.cases:
                if scenario_splits.setdefault(case.scenario, case.split) != case.split:
                    raise DatasetError(f"Scenario crosses registry splits: {case.scenario}")
                for turn in case.turns:
                    if isinstance(turn.input, AudioInput):
                        checksum = turn.input.audio.sha256
                        if asset_splits.setdefault(checksum, case.split) != case.split:
                            raise DatasetError("Identical audio crosses registry splits")
        return datasets

    def register(self, manifest_path: Path) -> RegistryEntry:
        """Register a new immutable version after complete asset validation."""
        path = manifest_path.resolve()
        if not path.is_relative_to(self.root):
            raise DatasetError("Manifest must be inside the registry root")
        manifest = Manifest.parse(read_json(path))
        entry = RegistryEntry.parse({
            "dataset_id": manifest.dataset_id, "version": manifest.version,
            "manifest": path.relative_to(self.root).as_posix(), "manifest_sha256": sha256_file(path),
        })
        self.root.mkdir(parents=True, exist_ok=True)
        with (self.root / ".registry.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            entries = self.entries() if self.path.exists() else ()
            for existing in entries:
                if (existing.dataset_id, existing.version) == (entry.dataset_id, entry.version):
                    if existing != entry:
                        raise DatasetError("Registered release is immutable; create a new version")
                    load_dataset(self.root, existing)
                    return existing
            candidate = load_dataset(self.root, entry)
            # Check the new release against existing splits before writing.
            scenarios = {}
            assets = {}
            for dataset in (*[load_dataset(self.root, item) for item in entries], candidate):
                for case in dataset.cases:
                    if scenarios.setdefault(case.scenario, case.split) != case.split:
                        raise DatasetError(f"Scenario crosses registry splits: {case.scenario}")
                    for turn in case.turns:
                        if isinstance(turn.input, AudioInput):
                            checksum = turn.input.audio.sha256
                            if assets.setdefault(checksum, case.split) != case.split:
                                raise DatasetError("Identical audio crosses registry splits")
            data = {"schema_version": SCHEMA_VERSION, "datasets": [
                asdict(item) for item in sorted((*entries, entry), key=lambda item: (item.dataset_id, _release_key(item.version)))
            ]}
            temporary = None
            try:
                with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.root, delete=False) as output:
                    temporary = Path(output.name)
                    json.dump(data, output, ensure_ascii=False, indent=2)
                    output.write("\n")
                os.replace(temporary, self.path)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
        return entry


def _release_key(release: str) -> tuple[int, ...]:
    return tuple(int(part) for part in release.split("."))
