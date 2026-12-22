"""Run matched, immutable dataset selections under explicitly declared configurations."""

from contextlib import nullcontext
import hashlib
from dataclasses import asdict, replace
from datetime import datetime, timezone
from importlib import metadata
import json
from pathlib import Path
import platform
import subprocess
from uuid import uuid4

from ..config import Settings
from ..live.rooms import LiveSettings
from .judge import ModelJudge
from .registry import DatasetRegistry, sha256_file
from .replay import Replay
from .schema import DatasetError, identifier, version, read_json
from .store import ResultStore
from .quota import QuotaLedger, Workload, model_problems


# Only model and inference parameters can vary. Service origins, credentials,
# local-only policy, and usage limits are supplied by the validated environment.
OVERRIDES = {
    "stt_model", "llm_model", "tts_voice", "tts_hindi_voice", "language",
    "max_context_turns", "vad_silence_ms", "vad_threshold", "vad_min_speech_ms",
    "vad_pre_roll_ms", "stt_partial_interval_ms", "llm_sentence_max_chars",
    "tts_chunk_queue_size", "live_filler_delay_ms",
}


def _fields(obj, required, optional=()):
    if not isinstance(obj, dict) or not set(required) <= set(obj) <= set(required) | set(optional):
        raise DatasetError(f"Expected fields {sorted(required)} with optional {sorted(optional)}")
    return obj


def _list(value, label):
    if not isinstance(value, list) or not value:
        raise DatasetError(f"{label} must be a nonempty array")
    return value


def _git(root: Path, *args) -> str | None:
    try:
        result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                                timeout=5, check=False)
        return result.stdout.strip() if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def provenance() -> dict:
    root = Path(__file__).resolve().parents[3]
    digest = hashlib.sha256()
    for path in sorted((root / "src" / "voiceresolve").rglob("*.py")) + [root / "pyproject.toml"]:
        if path.is_file():
            digest.update(str(path.relative_to(root)).encode() + b"\0" + path.read_bytes() + b"\0")
    packages = {}
    for package in ("voiceresolve", "faster-whisper", "ctranslate2", "onnxruntime", "numpy", "livekit", "httpx"):
        try:
            packages[package] = metadata.version(package)
        except metadata.PackageNotFoundError:
            packages[package] = None
    status = _git(root, "status", "--porcelain")
    return {"git_commit": _git(root, "rev-parse", "HEAD"),
            "git_dirty": bool(status) if status is not None else None,
            "source_sha256": digest.hexdigest(), "python": platform.python_version(),
            "platform": platform.system(), "machine": platform.machine(),
            "os_release": platform.release(), "packages": packages}


def config_snapshot(settings: Settings) -> dict:
    result = asdict(settings)
    result.pop("llm_base_url")
    result["monthly_external_budget_usd"] = str(result["monthly_external_budget_usd"])
    return result


def resolve_plan(path: Path, registry: DatasetRegistry, settings: Settings):
    plan = _fields(read_json(path), {"name", "datasets", "split", "adapter", "providers", "variants"}, {"judge"})
    name = identifier(plan["name"], "experiment name")
    split, adapter, providers = plan["split"], plan["adapter"], plan["providers"]
    if split not in ("dev", "held_out") or adapter not in ("offline", "webrtc") or providers not in ("fake", "local"):
        raise DatasetError("Invalid split, adapter or providers")
    selections = []
    seen = set()
    for spec in _list(plan["datasets"], "datasets"):
        _fields(spec, {"id", "version"}, {"cases"})
        dataset = registry.load(identifier(spec["id"], "dataset ID"), version(spec["version"]))
        key = (dataset.manifest.dataset_id, dataset.manifest.version)
        if key in seen:
            raise DatasetError("Duplicate dataset release")
        seen.add(key)
        available = {case.case_id: case for case in dataset.cases if case.split == split}
        ids = spec.get("cases")
        if ids is None:
            ids = list(available)
        else:
            ids = [identifier(id, "case ID") for id in _list(ids, "cases")]
        if not ids or len(set(ids)) != len(ids) or any(id not in available for id in ids):
            raise DatasetError(f"Cases must be unique members of {key[0]} / {split}")
        selections.append((dataset, [available[id] for id in ids], len(available)))
    variants = []
    names = set()
    for spec in _list(plan["variants"], "variants"):
        _fields(spec, {"name", "overrides"})
        label = identifier(spec["name"], "variant")
        if label in names:
            raise DatasetError("Duplicate variant name")
        names.add(label)
        overrides = spec["overrides"]
        if not isinstance(overrides, dict) or not set(overrides) <= OVERRIDES:
            raise DatasetError("Variant contains unsupported settings")
        for key, value in overrides.items():
            original = getattr(settings, key)
            if type(value) is not type(original) and not (type(original) is float and type(value) is int):
                raise DatasetError(f"Invalid type for variant setting {key}")
        variants.append((label, replace(settings, **overrides), overrides))
    judge_spec = plan.get("judge")
    calibration = None
    if judge_spec is not None:
        _fields(judge_spec, {"model"}, {"calibration"})
        if not isinstance(judge_spec["model"], str) or not judge_spec["model"].strip():
            raise DatasetError("Judge model must be a nonempty string")
        if judge_spec.get("calibration") is not None:
            if not isinstance(judge_spec["calibration"], str) or not judge_spec["calibration"].strip():
                raise DatasetError("Calibration must be a path string")
            calibration = read_json(path.parent / judge_spec["calibration"])
    count = sum(len(cases) for _, cases, _ in selections) * len(variants)
    manifest = {
        "schema_version": 1, "experiment_id": uuid4().hex,
        "name": name, "created_at": datetime.now(timezone.utc).isoformat(),
        "split": split, "adapter": adapter, "providers": providers, "selected_case_executions": count,
        "plan_sha256": sha256_file(path), "provenance": provenance(),
        "datasets": [{"dataset_id": dataset.manifest.dataset_id, "version": dataset.manifest.version,
                      "manifest_sha256": sha256_file(dataset.manifest_path), "case_ids": [case.case_id for case in cases],
                      "case_inputs": {case.case_id: [turn.input.kind for turn in case.turns] for case in cases},
                      "available_split_cases": available}
                     for dataset, cases, available in selections],
        "variants": [{"name": label, "overrides": overrides, "settings": config_snapshot(config)}
                     for label, config, overrides in variants],
        "judge": ({"model": judge_spec["model"], "calibration_sha256":
                   hashlib.sha256(json.dumps(calibration, sort_keys=True).encode()).hexdigest()
                   if calibration is not None else None} if judge_spec else None),
    }
    return manifest, selections, variants, judge_spec, calibration


def _admission_inputs(manifest, selections, variants, judge_spec):
    workload = Workload.replay("experiment", [case for _, cases, _ in selections for case in cases],
                               providers=manifest["providers"], judge=judge_spec is not None,
                               variants=len(variants))
    models = [config.llm_model for _, config, _ in variants] if manifest["providers"] == "local" else []
    if judge_spec:
        models.append(judge_spec["model"])
    problems = model_problems(*models)
    live = None
    if manifest["adapter"] == "webrtc":
        try:
            live = LiveSettings.from_env()
        except ValueError as error:
            if "LIVEKIT_API_KEY" not in str(error):
                raise
            problems += ("missing_livekit_credentials",)
    return workload, problems, live


def preview_experiment(path: Path, registry: DatasetRegistry, settings: Settings,
                       quota: QuotaLedger | None = None) -> dict:
    manifest, selections, variants, judge_spec, _ = resolve_plan(path, registry, settings)
    workload, problems, _ = _admission_inputs(manifest, selections, variants, judge_spec)
    quota = quota or QuotaLedger()
    return {"dry_run": True, "provider_availability_checked": False,
            "plan": {key: value for key, value in manifest.items()
                                       if key not in ("experiment_id", "created_at")},
            "admission": quota.preview(settings, workload, problems=problems)}


async def run_experiment(path: Path, registry: DatasetRegistry, store: ResultStore, settings: Settings,
                         *, quota: QuotaLedger | None = None) -> dict:
    manifest, selections, variants, judge_spec, calibration = resolve_plan(path, registry, settings)
    experiment_id = manifest["experiment_id"]
    workload, problems, live = _admission_inputs(manifest, selections, variants, judge_spec)
    quota = quota or QuotaLedger()
    live_unavailable = "missing_livekit_credentials" in problems
    # Preserve the skipped-run ledger for missing credentials, without charging quota.
    admission_context = (nullcontext({**quota.preview(settings, workload, problems=problems),
                                      "reservation_id": None}) if live_unavailable
                         else quota.admit(settings, workload, problems=problems))
    with admission_context as admission:
        manifest["admission"] = admission
        store.start(manifest)
        try:
            for label, config, _ in variants:
                judge = ModelJudge(config, judge_spec["model"], calibration) if judge_spec and not live_unavailable else None
                replay = None if live_unavailable else Replay(config, manifest["providers"], manifest["adapter"], live,
                                                              judge=judge)
                for dataset, cases, _ in selections:
                    run = {"variant": label, "dataset_id": dataset.manifest.dataset_id,
                           "version": dataset.manifest.version, "status": "skipped" if live_unavailable else "completed"}
                    if live_unavailable:
                        run["reason"] = "missing_livekit_credentials"
                    else:
                        try:
                            run["report"] = await replay.run(dataset, cases)
                        except Exception as error:
                            run.update(status="failed", reason=type(error).__name__)
                    store.save_run(experiment_id, run)
        except BaseException:
            store.finish(experiment_id, interrupted=True)
            raise
        store.finish(experiment_id)
    return store.load(experiment_id)
