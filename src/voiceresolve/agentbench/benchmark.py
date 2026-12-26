"""Matched local experiments. Export numeric observations, never conversations."""
import asyncio
import os
import platform
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean, median
from time import monotonic, perf_counter, process_time

from ..business.workflow import BusinessWorkflow
from ..config import Settings
from .business_eval import load_cases, run_evaluation, workload
from .quota import AdmissionDenied, QuotaLedger, Workload, model_problems
from .telemetry import aggregate_latency


class FixedLookup(BusinessWorkflow):
    """Benchmark-only linear record path. Fail closed on unsupported intents."""

    def _graph(self, state):
        state["deadline"] = monotonic() + self.timeout_seconds
        for name in ("authenticate", "route_intent", "lookup", "render"):
            if state["next_node"] != name:
                # Preserve authentication failures and safe clarification paths.
                route = state["next_node"]
                if route not in ("deny", "escalate", "clarify"):
                    raise ValueError("Fixed baseline supports record lookups only")
                state = self._checkpoint_node(route, getattr(self, route))(state)
                state = self._checkpoint_node("render", self.render)(state)
                return state
            state = self._checkpoint_node(name, getattr(self, name))(state)
        return state


class DenseWorkflow(BusinessWorkflow):
    @classmethod
    def from_settings(cls, toolkit, settings):
        toolkit.retrieval_mode = "dense"
        return super().from_settings(toolkit, settings)


def workflow(arm):
    from ..business.specialists import workflow_for
    if arm == "fixed":
        return FixedLookup
    if arm == "dense":
        return DenseWorkflow
    return workflow_for(arm)


def summarize(rows):
    if not rows:
        raise ValueError("Empty benchmark")
    summary = {}
    for arm in sorted({row["arm"] for row in rows}):
        samples = [row for row in rows if row["arm"] == arm]
        metrics = {}
        for key in ("wer", "cer", "recall", "reciprocal_rank", "citation_precision", "audio_seconds"):
            values = [row[key] for row in samples if row.get(key) is not None]
            if values:
                metrics[key] = mean(values)
        for key in ("tools", "prompt_tokens", "completion_tokens", "embeddings", "chunks"):
            values = [row[key] for row in samples if row.get(key) is not None]
            if values:
                metrics[key] = sum(values)
                metrics[key + "_samples"] = len(values)
        summary[arm] = {"n": len(samples), "passed": sum(row["passed"] for row in samples),
                        "errors": sum("error" in row for row in samples),
                        "latency": aggregate_latency(samples), **metrics}
    return summary


async def paired(cases, arms, measure):
    rows = []
    for i, case in enumerate(cases):
        for arm in (arms if i % 2 == 0 else arms[::-1]):
            start = perf_counter()
            try:
                observation = await measure(case, arm)
            except Exception as exc:
                observation = {"passed": False, "error": type(exc).__name__}
            rows.append({"case_id": case.case_id, "arm": arm, "wall_ms": (perf_counter()-start)*1000,
                         **observation})
    deltas = []
    wins = losses = 0
    for a, b in zip(rows[::2], rows[1::2]):
        base, challenger = (a, b) if a["arm"] == arms[0] else (b, a)
        if "error" not in base and "error" not in challenger:
            wins += int(challenger["passed"] and not base["passed"])
            losses += int(base["passed"] and not challenger["passed"])
            deltas.append(challenger["wall_ms"] - base["wall_ms"])
    return {"arms": arms, "summary": summarize(rows), "observations": rows,
            "challenger_wins": wins, "challenger_losses": losses,
            "paired_wall_delta_ms": median(deltas) if deltas else None, "complete_pairs": len(deltas)}


async def business(cases, arms, credentials, settings):
    from ..business.policies.embedding import OllamaEmbedder

    class Meter(OllamaEmbedder):
        calls = 0

        def embed(self, *args, **kwargs):
            self.calls += 1
            return super().embed(*args, **kwargs)

    async def measure(case, arm):
        meter = Meter.from_env()
        result = await run_evaluation([case], [arm], credentials, settings, embedder=meter,
                                      workflow_factory=workflow)
        row = result["results"][0]
        turns = row["turns"]
        return {"passed": row["passed"] and result["status"] == "passed",
                "case_ms": row["elapsed_ms"], "tools": sum(len(t.get("tools", [])) for t in turns),
                "embeddings": meter.calls, "models": result["retrieval_models"],
                "failed_checks": [k for t in turns for k, v in t["checks"].items() if not v],
                **{k: turns[0].get(k) for k in ("recall", "reciprocal_rank", "citation_precision")}}

    return await paired(cases, arms, measure)


async def voice(dataset, cases, settings):
    from types import SimpleNamespace

    from ..audio import normalize, read_wav
    from ..context import Conversation
    from ..contracts import Message, Session
    from ..prompts import SYSTEM_PROMPT
    from ..providers.whisper import WhisperSTT
    from .assertions import Evidence, evaluate_assertions
    from .metrics import transcript_metrics
    from .replay import Replay
    from .telemetry import TurnTrace, usage_report

    models = {name: WhisperSTT(replace(settings, stt_model=name)) for name in ("small", "tiny")}
    clips = {c.case_id: normalize(read_wav(dataset.audio_path(c.turns[0].input))) for c in cases}

    async def transcribe(case, arm):
        audio = clips[case.case_id]
        model = models[arm]
        cold = model.model_revision is None
        cpu = process_time()
        start = perf_counter()
        transcript = await model.transcribe(audio, Session().new_turn())
        elapsed = (perf_counter() - start) * 1000
        cpu_ms = (process_time() - cpu) * 1000
        scores = transcript_metrics(case.turns[0].input.reference_transcript, transcript.text)
        from faster_whisper.utils import download_model
        size = (Path(download_model(arm, local_files_only=True)) / "model.bin").stat().st_size
        return {"passed": scores["wer"]["rate"] == 0, "wer": scores["wer"]["rate"],
                "cer": scores["cer"]["rate"], "stt_ms": elapsed, "cpu_ms": cpu_ms,
                "cold": cold, "model_bytes": size, "revision": model.model_revision,
                "audio_seconds": audio.duration_seconds, "real_time_factor": elapsed / (audio.duration_seconds * 1000)}

    cpu_result = await paired(cases, ("small", "tiny"), transcribe)
    runtime = Replay(settings, "local", "offline")
    runtime.stt = models["small"]

    def tokens(turn):
        usage = usage_report(runtime.usage.pop(turn.turn_id, None), attempted=True, local=True)
        return {k: usage[k] for k in ("model", "model_digest", "prompt_tokens", "completion_tokens")}

    async def generate(case, arm):
        conversation = Conversation(Session(), SYSTEM_PROMPT)
        trace = TurnTrace()
        first = None
        chunks = 0

        async def receive(audio):
            nonlocal first, chunks
            if first is None:
                first = trace.offset_ms()
            chunks += 1

        async with asyncio.timeout(settings.timeout_seconds * 3):
            result = await conversation.voice_reply(clips[case.case_id], runtime.stt, runtime.llm,
                                                    runtime.tts, trace.append,
                                                    on_audio=receive if arm == "stream" else None)
        latency = trace.latency(adapter="offline", audio=True)
        checks = evaluate_assertions(case.turns[0].expected, status="completed", reply=result.text,
                                     evidence=Evidence(tools=(), actions=(), citations=()), prior_user_text="")
        return {"passed": checks["status"] == "passed" and (arm == "batch" or chunks > 0),
                "first_ready_ms": first if arm == "stream" else latency["wall_ms"],
                "chunks": chunks if arm == "stream" else 1, "audio_seconds": result.audio.duration_seconds,
                "voice_ms": latency["wall_ms"], "stt_ms": latency["stt_ms"], "llm_ms": latency["llm_ms"],
                "tts_ms": latency["tts_ms"], **tokens(result.turn)}

    async def recall(case, arm):
        history = []
        for prompt, answer in (("My order reference is " + case.reference, "I have the reference."),
                               ("Please answer briefly.", "Of course."), ("Use English.", "Okay.")):
            history.extend((Message("user", prompt), Message("assistant", answer)))
        if arm == "compact":
            history = history[:2] + history[-2:]
        prompt = "Repeat only my order reference."
        messages = (Message("system", SYSTEM_PROMPT), *history, Message("user", prompt))
        turn = Session().new_turn()
        start = perf_counter()
        answer = await runtime.llm.generate(messages, turn)
        return {"passed": answer.strip().strip(".").upper() == case.reference,
                "llm_ms": (perf_counter() - start) * 1000, **tokens(turn)}

    probes = [SimpleNamespace(case_id="synthetic-order-recall", reference="VR-4812")]
    return {"cpu_int8": cpu_result, "generation": await paired(cases[:1], ("batch", "stream"), generate),
            "context": await paired(probes, ("full", "compact"), recall)}


def main():
    import argparse
    import json
    from .registry import DatasetRegistry, sha256_file

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", choices=("voice", "workflow", "retrieval", "agents"))
    parser.add_argument("--credentials", type=Path, default=Path("output/business/demo-access.json"))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--strict", action="store_true", help="Also fail on quality misses")
    args = parser.parse_args()
    settings = Settings.from_env()
    settings.validate_local_policy()
    ledger = QuotaLedger()
    if args.suite == "voice":
        dataset = DatasetRegistry().load("voice-en", "1.0.0")
        cases = list(dataset.cases[:2])
        if len(cases) != 2 or any(len(c.turns) != 1 or c.split != "dev" for c in cases):
            raise ValueError("Expected two single-turn development clips")
        digest = sha256_file(dataset.manifest_path)
        plan = Workload("benchmark", 8, 8, 8, 4, 0)
        problems = model_problems(settings.llm_model)
    else:
        _, cases, digest = load_cases(Path("config/agentbench/business-phase4.json"))
        if args.suite == "workflow":
            cases = [c for c in cases if c.case_id in ("order-followup", "fintech-payment", "hinglish-refund",
                                                        "missing-reference", "other-customer")]
            arms = ("fixed", "single")
        elif args.suite == "retrieval":
            cases = [c for c in cases if c.case_id in ("return-policy", "hindi-refund-policy")]
            arms = ("dense", "single")
        else:
            arms = ("single", "specialist")
        if not cases:
            raise ValueError("Missing benchmark cases")
        plan = workload(cases, arms)
        problems = model_problems(os.getenv("VOICE_POLICY_EMBEDDING_MODEL", "nomic-embed-text:v1.5")) if plan.quota_cases else ()
    report = {"suite": args.suite, "dataset_sha256": digest, "case_ids": [c.case_id for c in cases],
              "utc": datetime.now(timezone.utc).isoformat(), "machine": platform.machine(),
              "external_cost_usd": 0, "local_compute_cost_usd": None, "release": "human_review_required"}
    if args.dry_run:
        report["admission"] = ledger.preview(settings, plan, problems=problems)
        print(json.dumps(report, indent=2))
        return int(not report["admission"]["allowed"])
    with ledger.admit(settings, plan, problems=problems) as admission:
        report["admission"] = admission
        if args.suite == "voice":
            report["comparisons"] = asyncio.run(voice(dataset, cases, settings))
        else:
            report["comparisons"] = {args.suite: asyncio.run(business(cases, arms, args.credentials, settings))}
    data = json.dumps(report, indent=2, allow_nan=False)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(data + "\n")
    for key, result in report["comparisons"].items():
        print(key, json.dumps(result["summary"]))
    rows = [row for result in report["comparisons"].values() for row in result["observations"]]
    if any("error" in row for row in rows):
        return 1
    return 2 if args.strict and any(not row["passed"] for row in rows) else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except AdmissionDenied as exc:
        raise SystemExit(str(exc)) from None
