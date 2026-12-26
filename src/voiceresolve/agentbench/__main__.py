"""Inspect and validate local AgentBench dataset releases."""

import argparse
import asyncio
from dataclasses import asdict
import json
from pathlib import Path

from ..privacy import sanitized, redact
from .registry import DatasetRegistry
from .schema import DatasetError, SPLITS


def main() -> None:
    parser = argparse.ArgumentParser(description="VoiceResolve AgentBench dataset registry")
    parser.add_argument("--root", type=Path, default=Path("datasets"))
    from .store import DEFAULT_STORE
    parser.add_argument("--store", type=Path, default=DEFAULT_STORE, help="AgentBench SQLite results")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="List registered dataset releases")
    validate = commands.add_parser("validate", help="Verify manifests, case schema and audio integrity")
    validate.add_argument("dataset", nargs="?")
    validate.add_argument("--version")
    show = commands.add_parser("show", help="Show independently authored dataset cases")
    show.add_argument("dataset")
    show.add_argument("--version")
    show.add_argument("--split", choices=SPLITS)
    show.add_argument("--case")
    show.add_argument("--limit", type=int)
    register = commands.add_parser("register", help="Validate and register an immutable release")
    register.add_argument("manifest", type=Path)
    replay = commands.add_parser("replay", help="Run selected cases through the production voice runtime")
    replay.add_argument("dataset")
    replay.add_argument("--version")
    replay.add_argument("--split", choices=SPLITS, default="dev")
    replay.add_argument("--case")
    replay.add_argument("--input", choices=("audio", "text"))
    replay.add_argument("--limit", type=int)
    replay.add_argument("--adapter", choices=("offline", "webrtc"), default="offline")
    replay.add_argument("--providers", choices=("fake", "local"), default="fake")
    replay.add_argument("--output", type=Path, help="Write JSON results to this local file")
    replay.add_argument("--dry-run", action="store_true", help="Preview selection and quota without provider calls")
    replay.add_argument("--judge", choices=("off", "local"), default="off")
    replay.add_argument("--judge-model", help="Installed Ollama model for semantic scoring")
    replay.add_argument("--calibration", type=Path, help="Calibration JSON for the exact judge model and rubric")
    replay.add_argument("--fail-on-assertion", action="store_true", help="Exit nonzero on a failed or unverified hard assertion")
    calibrate = commands.add_parser("calibrate", help="Calibrate an installed local model on authored judge examples")
    calibrate.add_argument("--judge-model")
    calibrate.add_argument("--dry-run", action="store_true", help="Preview calibration and quota without provider calls")
    calibrate.add_argument("--output", type=Path, help="Write the calibration JSON report")
    calibrate.add_argument("--reviewed-labels", type=Path, help="Human-reviewed example labels JSON")
    examples = commands.add_parser("calibration-examples", help="Export examples and template for human review")
    examples.add_argument("--output", type=Path)
    transcript = commands.add_parser("transcript-metrics", help="Score a reference and predicted transcript")
    transcript.add_argument("reference")
    transcript.add_argument("hypothesis")
    vad = commands.add_parser("vad-metrics", help="Measure local VAD on a WAV")
    vad.add_argument("wav", type=Path)
    labels = vad.add_mutually_exclusive_group()
    labels.add_argument("--speech-interval-ms", type=float, nargs=2, metavar=("START", "END"))
    labels.add_argument("--reference-silence", action="store_true")
    experiment = commands.add_parser("experiment", help="Execute and persist a versioned experiment plan")
    experiment.add_argument("plan", type=Path)
    experiment.add_argument("--dry-run", action="store_true", help="Validate plan and preview quota without execution")
    experiment.add_argument("--output", type=Path, help="Write experiment summary or dry-run JSON")
    commands.add_parser("quota", help="Inspect persistent UTC quota and monthly external budget")
    commands.add_parser("experiments", help="List stored experiments")
    result_view = commands.add_parser("experiment-show", help="Show a stored experiment")
    result_view.add_argument("experiment_id", nargs="?", default="latest")
    comparison = commands.add_parser("compare", help="Compare configurations on matched turns")
    comparison.add_argument("experiment_id", nargs="?", default="latest")
    comparison.add_argument("--baseline", help="Stored baseline experiment (default: first variant in same experiment)")
    regression = commands.add_parser("gate", help="Evaluate hard checks and optional matched regression thresholds")
    regression.add_argument("experiment_id", nargs="?", default="latest")
    regression.add_argument("--baseline")
    regression.add_argument("--max-wer-increase", type=float, default=.05)
    regression.add_argument("--max-cer-increase", type=float, default=.05)
    regression.add_argument("--max-latency-increase", type=float, help="Relative p95 wall time increase, e.g. 0.2")
    regression.add_argument("--require-judged", action="store_true")
    regression.add_argument("--output", type=Path)
    report = commands.add_parser("report", help="Render a stored experiment as Markdown")
    report.add_argument("experiment_id", nargs="?", default="latest")
    report.add_argument("--output", type=Path)
    business = commands.add_parser("business-eval", help="Run matched single/specialist business, retrieval and security labels")
    business.add_argument("manifest", type=Path)
    business.add_argument("--credentials", type=Path, default=Path("output/business/demo-access.json"))
    business.add_argument("--variant", choices=("single", "specialist", "both"), default="both")
    business.add_argument("--suite", choices=("business", "retrieval", "security"))
    business.add_argument("--case")
    business.add_argument("--dry-run", action="store_true")
    business.add_argument("--output", type=Path)
    args = parser.parse_args()
    registry = DatasetRegistry(args.root)
    try:
        if args.command == "business-eval":
            from ..config import Settings
            from .business_eval import load_cases, run_evaluation, workload
            from .quota import QuotaLedger, model_problems
            import os
            dataset, cases, digest = load_cases(args.manifest, suite=args.suite, case_id=args.case)
            variants = ("single", "specialist") if args.variant == "both" else (args.variant,)
            settings = Settings.from_env()
            plan = workload(cases, variants)
            quota = QuotaLedger()
            problems = model_problems(os.environ.get("VOICE_POLICY_EMBEDDING_MODEL", "nomic-embed-text:v1.5")) if plan.quota_cases else ()
            metadata = {"schema_version": 1, "split": dataset.split, "dataset_sha256": digest,
                        "variants": variants, "case_ids": [case.case_id for case in cases]}
            if args.dry_run:
                result = {**metadata, "dry_run": True, "admission": quota.preview(settings, plan, problems=problems)}
            else:
                with quota.admit(settings, plan, problems=problems) as admission:
                    result = {**metadata, **asyncio.run(run_evaluation(cases, variants, args.credentials, settings)),
                              "admission": admission}
        elif args.command == "quota":
            from ..config import Settings
            from .quota import QuotaLedger
            ledger = QuotaLedger()
            result = {"ledger": str(ledger.path), **ledger.status(Settings.from_env())}
        elif args.command == "experiment" and args.dry_run:
            from ..config import Settings
            from .experiment import preview_experiment
            result = preview_experiment(args.plan, registry, Settings.from_env())
        elif args.command in {"experiment", "experiments", "experiment-show", "compare", "gate", "report"}:
            from .store import ResultStore
            from .results import summarize, compare, gate

            store = ResultStore(args.store, readonly=args.command != "experiment")
            if args.command == "experiment":
                from ..config import Settings
                from .experiment import run_experiment
                stored = asyncio.run(run_experiment(args.plan, registry, store, Settings.from_env()))
                result = summarize(stored)
            elif args.command == "experiments":
                result = store.list()
            else:
                stored = store.load(args.experiment_id)
                if args.command == "experiment-show":
                    result = stored
                elif args.command == "compare":
                    result = compare(stored, store.load(args.baseline) if args.baseline else None)
                elif args.command == "gate":
                    result = gate(stored, baseline=store.load(args.baseline) if args.baseline else None,
                                  max_wer_increase=args.max_wer_increase, max_cer_increase=args.max_cer_increase,
                                  max_latency_increase=args.max_latency_increase, require_judged=args.require_judged)
                else:
                    from .report import render_report
                    markdown = redact(render_report(stored))
                    if args.output:
                        args.output.parent.mkdir(parents=True, exist_ok=True)
                        args.output.write_text(markdown, encoding="utf-8")
                    print(markdown)
                    return
        elif args.command == "list":
            result = [asdict(entry) for entry in registry.entries()]
        elif args.command == "validate":
            if args.version and not args.dataset:
                parser.error("--version requires a dataset ID")
            datasets = (registry.load(args.dataset, args.version),) if args.dataset else registry.validate_all()
            result = {"valid": True, "datasets": [dataset.summary() for dataset in datasets]}
        elif args.command == "show":
            if args.limit is not None and args.limit < 1:
                parser.error("--limit must be positive")
            dataset = registry.load(args.dataset, args.version)
            cases = [case for case in dataset.cases
                     if (not args.split or args.split == case.split)
                     and (not args.case or args.case == case.case_id)]
            if args.case and not cases:
                raise DatasetError(f"Unknown case: {args.case}")
            result = {**dataset.summary(), "directory": str(dataset.manifest_path.parent),
                      "selected_cases": len(cases),
                      "items": [asdict(case) for case in cases[:args.limit]]}
        elif args.command == "replay":
            from ..config import Settings
            from ..live.rooms import LiveSettings
            from .replay import Replay
            from .judge import ModelJudge
            from .schema import read_json
            from .quota import QuotaLedger, Workload, model_problems

            if args.limit is not None and args.limit < 1:
                parser.error("--limit must be positive")
            dataset = registry.load(args.dataset, args.version)
            cases = [case for case in dataset.cases if case.split == args.split
                     and (args.case is None or args.case == case.case_id)
                     and (args.input is None or all(turn.input.kind == args.input for turn in case.turns))]
            cases = cases[:args.limit]
            if not cases:
                raise DatasetError("No cases match the selected split, case and input type")
            settings = Settings.from_env()
            if args.judge == "off" and (args.judge_model or args.calibration):
                parser.error("--judge-model and --calibration require --judge local")
            judge_model = args.judge_model or settings.llm_model
            calibration = read_json(args.calibration) if args.calibration else None
            models = [settings.llm_model] if args.providers == "local" else []
            if args.judge == "local":
                models.append(judge_model)
            problems = model_problems(*models)
            live = None
            if args.adapter == "webrtc":
                try:
                    live = LiveSettings.from_env()
                except ValueError as error:
                    if "LIVEKIT_API_KEY" not in str(error):
                        raise
                    problems += ("missing_livekit_credentials",)
            workload = Workload.replay("replay", cases, providers=args.providers, judge=args.judge == "local")
            quota = QuotaLedger()
            if args.dry_run:
                result = {"dry_run": True, "provider_availability_checked": False,
                          "dataset_id": dataset.manifest.dataset_id,
                          "version": dataset.manifest.version, "split": args.split,
                          "adapter": args.adapter, "providers": args.providers,
                          "models": {"stt": settings.stt_model if args.providers == "local" else "scripted",
                                     "llm": settings.llm_model if args.providers == "local" else "fake",
                                     "tts": [settings.tts_voice, settings.tts_hindi_voice]
                                            if args.providers == "local" else "tone",
                                     "judge": judge_model if args.judge == "local" else None},
                          "case_ids": [case.case_id for case in cases],
                          "admission": quota.preview(settings, workload, problems=problems)}
            else:
                with quota.admit(settings, workload, problems=problems) as admission:
                    judge = (ModelJudge(settings, judge_model, calibration) if args.judge == "local" else None)
                    result = asyncio.run(Replay(settings, args.providers, args.adapter, live, judge=judge).run(dataset, cases))
                    result["admission"] = admission
        elif args.command == "calibrate":
            from ..config import Settings
            from .judge import CALIBRATION_EXAMPLES, ModelJudge, calibration_labels
            from .schema import read_json
            from .quota import QuotaLedger, Workload, model_problems

            settings = Settings.from_env()
            review = read_json(args.reviewed_labels) if args.reviewed_labels else None
            calibration_labels(review)
            model = args.judge_model or settings.llm_model
            workload = Workload.calibration(len(CALIBRATION_EXAMPLES))
            problems = model_problems(model)
            quota = QuotaLedger()
            if args.dry_run:
                result = {"dry_run": True, "provider_availability_checked": False, "judge_model": model,
                          "example_ids": [example["id"] for example in CALIBRATION_EXAMPLES],
                          "admission": quota.preview(settings, workload, problems=problems)}
            else:
                with quota.admit(settings, workload, problems=problems) as admission:
                    result = asyncio.run(ModelJudge(settings, model).calibrate(review))
                    result["admission"] = admission
        elif args.command == "calibration-examples":
            from .judge import review_template
            result = review_template()
        elif args.command == "transcript-metrics":
            from .metrics import NORMALIZATION, transcript_metrics
            result = {"normalization": NORMALIZATION, **transcript_metrics(args.reference, args.hypothesis)}
        elif args.command == "vad-metrics":
            from ..audio import read_wav
            from ..config import Settings
            from ..live.vad import NoSpeechError, detect_endpoint
            from .metrics import vad_metrics, validate_interval
            audio = read_wav(args.wav)
            duration_ms = audio.duration_seconds * 1000
            reference = validate_interval([] if args.reference_silence else args.speech_interval_ms, duration_ms)
            try:
                endpoint = detect_endpoint(audio, Settings.from_env())
                result = vad_metrics(duration_ms, reference, start_ms=endpoint.speech_start_ms,
                                     end_ms=endpoint.speech_end_ms, endpoint_ms=endpoint.endpoint_ms,
                                     reason=endpoint.reason)
            except NoSpeechError:
                result = vad_metrics(duration_ms, reference, reason="track_end")
            result = {"audio_duration_ms": duration_ms, **result}
        else:
            result = asdict(registry.register(args.manifest))
        formatted = json.dumps(sanitized(result), ensure_ascii=False, indent=2)
        if args.command in {"replay", "calibrate", "calibration-examples", "gate", "experiment", "business-eval"} and args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(formatted + "\n", encoding="utf-8")
        print(formatted)
        if isinstance(result, dict) and result.get("dry_run"):
            if not result["admission"]["allowed"]:
                raise SystemExit(1)
            return
        if args.command == "replay" and (result["statuses"].get("failed") or
                                          result["statuses"].get("skipped", 0) == result["metrics"]["turns"] or
                                          (args.fail_on_assertion and any(result["assertions"].get(status)
                                                                         for status in ("failed", "unverified")))):
            raise SystemExit(1)
        if args.command == "business-eval" and result["status"] != "passed":
            raise SystemExit(1)
        if args.command == "gate" and result["status"] != "passed":
            raise SystemExit(1 if result["status"] == "failed" else 2)
        if args.command == "calibrate" and not result["summary"]["qualified"]:
            raise SystemExit(1)
    except (ValueError, OSError) as error:
        raise SystemExit(f"{type(error).__name__}: {error}") from None


if __name__ == "__main__":
    main()
