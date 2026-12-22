"""Matched experiment summaries and deterministic regression decisions."""

from collections import Counter
from math import isfinite

from .metrics import aggregate_metrics
from .telemetry import aggregate_latency, aggregate_usage


def variant_turns(experiment: dict, variant: str) -> dict:
    return {
        (run["dataset_id"], run["version"], case["case_id"], turn["index"]): turn
        for run in experiment["runs"] if run["variant"] == variant and run.get("report")
        for case in run["report"]["items"] for turn in case["turns"]
    }


def expected_turns(experiment: dict) -> set[tuple]:
    return {(dataset["dataset_id"], dataset["version"], case_id, index)
            for dataset in experiment["datasets"] for case_id, inputs in dataset["case_inputs"].items()
            for index in range(1, len(inputs) + 1)}


def summarize_turns(turns: list[dict], providers: str) -> dict:
    metrics = aggregate_metrics(turns)
    latency = aggregate_latency([turn["latency"] for turn in turns if turn.get("latency")])
    runtime_usage = aggregate_usage([turn["usage"] for turn in turns if turn.get("usage")])
    judge_usage = aggregate_usage([turn["judge"]["usage"] for turn in turns if turn.get("judge")])
    measured = metrics["transcript_samples"] > 0 and providers == "local"
    return {
        "turns": len(turns), "execution": dict(Counter(turn["status"] for turn in turns)),
        "assertions": dict(Counter(turn["assertions"]["status"] for turn in turns)),
        "verdicts": dict(Counter(turn["verdict"] for turn in turns)),
        "transcript_samples": metrics["transcript_samples"], "vad_samples": metrics["vad_samples"],
        "vad_detected": metrics["vad_detected"], "vad_annotated_samples": metrics["vad_annotated_samples"],
        "wer": metrics["wer"]["rate"] if measured else None,
        "cer": metrics["cer"]["rate"] if measured else None,
        "fixture_wer": metrics["wer"]["rate"] if providers == "fake" else None,
        "fixture_cer": metrics["cer"]["rate"] if providers == "fake" else None,
        "latency": latency, "runtime_usage": runtime_usage, "judge_usage": judge_usage,
        "external_cost_usd": runtime_usage["external_cost_usd"] + judge_usage["external_cost_usd"],
    }


def summarize(experiment: dict) -> dict:
    rows = []
    for variant in experiment["variants"]:
        label = variant["name"]
        runs = [run for run in experiment["runs"] if run["variant"] == label]
        for run in runs:
            if run.get("report"):
                report = run["report"]
                turns = [turn for case in report["items"] for turn in case["turns"]]
                stats = summarize_turns(turns, experiment["providers"])
                rows.append({"variant": label, "dataset": run["dataset_id"], "version": run["version"],
                             "run_status": run["status"], "models": report["models"], **stats})
            else:
                rows.append({"variant": label, "dataset": run["dataset_id"], "version": run["version"],
                             "run_status": run["status"], "reason": run.get("reason"),
                             **summarize_turns([], experiment["providers"])})
        turns = list(variant_turns(experiment, label).values())
        rows.append({"variant": label, "dataset": "all", "version": None, "run_status": None,
                     **summarize_turns(turns, experiment["providers"])})
    return {"experiment_id": experiment["experiment_id"], "name": experiment["name"],
            "split": experiment["split"], "adapter": experiment["adapter"], "providers": experiment["providers"],
            "status": experiment["status"], "expected_turns_per_variant": len(expected_turns(experiment)),
            "admission": experiment.get("admission"),
            "rows": rows}


def coverage_issues(experiment: dict) -> list[str]:
    """Check artifact identity and turn coverage against the immutable experiment selection."""
    selections = {(spec["dataset_id"], spec["version"]): spec for spec in experiment["datasets"]}
    variants = {variant["name"] for variant in experiment["variants"]}
    issues = []
    for run in experiment["runs"]:
        spec = selections.get((run["dataset_id"], run["version"]))
        label = f"{run['variant']}/{run['dataset_id']}"
        if spec is None or run["variant"] not in variants:
            issues.append(f"{label}: run is outside the declared selection")
            continue
        report = run.get("report")
        if run["status"] != "completed":
            continue
        if report is None:
            issues.append(f"{label}: completed run has no replay artifact")
            continue
        if (report["dataset_id"], report["version"], report["dataset_manifest_sha256"],
                report["adapter"], report["providers"]) != (
                spec["dataset_id"], spec["version"], spec["manifest_sha256"],
                experiment["adapter"], experiment["providers"]):
            issues.append(f"{label}: replay artifact identity differs from experiment")
        cases = report["items"]
        ids = [case["case_id"] for case in cases]
        if len(ids) != len(set(ids)) or set(ids) != set(spec["case_ids"]):
            issues.append(f"{label}: duplicate or mismatched cases")
        for case in cases:
            kinds = spec["case_inputs"].get(case["case_id"])
            actual = [(turn["index"], turn["input_kind"]) for turn in case["turns"]]
            if (kinds is None or actual != list(enumerate(kinds, 1)) or case["split"] != experiment["split"]):
                issues.append(f"{label}/{case['case_id']}: mismatched turn structure or split")
    return issues


def _compatible(left: dict, right: dict) -> bool:
    def selection(item):
        return sorted((spec["dataset_id"], spec["version"], spec["manifest_sha256"],
                       sorted(spec["case_ids"])) for spec in item["datasets"])
    return (left["split"] == right["split"] and left["adapter"] == right["adapter"]
            and left["providers"] == right["providers"] and selection(left) == selection(right)
            and expected_turns(left) == expected_turns(right))


def _metric_delta(candidate: dict, baseline: dict, field: str):
    if candidate[field] is None or baseline[field] is None:
        return None
    return candidate[field] - baseline[field]


def compare(experiment: dict, baseline: dict | None = None) -> dict:
    baseline = baseline or experiment
    if not _compatible(experiment, baseline):
        raise ValueError("Comparison requires the same releases, case selection, split, adapter and provider mode")
    variants = [variant["name"] for variant in experiment["variants"]]
    reference = baseline["variants"][0]["name"]
    before = variant_turns(baseline, reference)
    integrity_ok = not coverage_issues(experiment) and not coverage_issues(baseline)
    rows = []
    for name in variants:
        after = variant_turns(experiment, name)
        keys = sorted(set(before) & set(after))
        prior = summarize_turns([before[key] for key in keys], baseline["providers"])
        current = summarize_turns([after[key] for key in keys], experiment["providers"])
        complete = integrity_ok and set(keys) == expected_turns(experiment) and all(
            before[key]["status"] in {"completed", "no_speech"} and after[key]["status"] in {"completed", "no_speech"}
            for key in keys
        )
        rows.append({
            "variant": name, "baseline_variant": reference,
            "matched_turns": len(keys), "complete_match": complete,
            "baseline": prior, "candidate": current,
            "wer_delta": _metric_delta(current, prior, "wer") if complete else None,
            "cer_delta": _metric_delta(current, prior, "cer") if complete else None,
            "new_hard_failures": [{"dataset_id": key[0], "version": key[1], "case_id": key[2], "turn": key[3]}
                                  for key in keys if before[key]["assertions"]["status"] == "passed"
                                  and after[key]["assertions"]["status"] != "passed"],
        })
    return {"experiment_id": experiment["experiment_id"], "baseline_id": baseline["experiment_id"],
            "baseline_variant": reference, "rows": rows}


def gate(experiment: dict, *, baseline: dict | None = None, max_wer_increase: float = .05,
         max_cer_increase: float = .05, max_latency_increase: float | None = None,
         require_judged: bool = False) -> dict:
    for threshold in (max_wer_increase, max_cer_increase, max_latency_increase):
        if threshold is not None and (not isfinite(threshold) or threshold < 0):
            raise ValueError("Regression tolerances must be finite and nonnegative")
    failures = coverage_issues(experiment)
    skipped = []
    expected = expected_turns(experiment)
    if experiment["status"] != "completed":
        skipped.append("Experiment did not finish")
    for variant in experiment["variants"]:
        name = variant["name"]
        turns = variant_turns(experiment, name)
        if set(turns) != expected:
            skipped.append(f"{name}: incomplete turn coverage ({len(turns)}/{len(expected)})")
        for key, turn in turns.items():
            label = f"{name}/{key[0]}/{key[2]}/{key[3]}"
            if turn["status"] == "skipped":
                skipped.append(f"{label}: runtime skipped")
                continue
            if turn["status"] == "failed" or turn["assertions"]["status"] in ("failed", "unverified"):
                failures.append(f"{label}: runtime or hard assertion failed")
            elif turn["assertions"]["status"] != "passed":
                skipped.append(f"{label}: hard assertion unavailable")
            if turn["verdict"] == "failed" and turn["assertions"]["status"] == "passed":
                failures.append(f"{label}: calibrated semantic judgment failed")
            if require_judged and turn["verdict"] not in ("passed", "failed"):
                skipped.append(f"{label}: semantic verdict unavailable")
            if turn["input_kind"] == "audio" and turn["status"] in ("completed", "no_speech"):
                metric = turn.get("transcript_metrics")
                if metric is None:
                    skipped.append(f"{label}: transcript metric unavailable")
                elif experiment["providers"] == "fake" and any(
                    metric["wer"][key] for key in ("substitutions", "deletions", "insertions")
                ):
                    failures.append(f"{label}: scripted transcript deviated from fixture")
    for run in experiment["runs"]:
        if run["status"] == "failed":
            failures.append(f"{run['variant']}/{run['dataset_id']}: run failed ({run.get('reason')})")
        if run["status"] == "skipped":
            skipped.append(f"{run['variant']}/{run['dataset_id']}: run skipped ({run.get('reason')})")
    if baseline is not None:
        if gate(baseline)["status"] != "passed":
            skipped.append("Baseline hard gate did not pass")
        comparison = compare(experiment, baseline)
        for row in comparison["rows"]:
            name = row["variant"]
            if not row["complete_match"]:
                skipped.append(f"{name}: incomplete matched comparison")
                continue
            if row["new_hard_failures"]:
                failures.append(f"{name}: new hard failures on matched turns")
            if experiment["providers"] == "local":
                for key, limit in (("wer_delta", max_wer_increase), ("cer_delta", max_cer_increase)):
                    value = row[key]
                    if value is None:
                        # Text-only comparisons have no eligible audio measurements.
                        if any(kind == "audio" for spec in experiment["datasets"]
                               for inputs in spec["case_inputs"].values() for kind in inputs):
                            skipped.append(f"{name}: {key} unavailable")
                    elif value > limit + 1e-12:
                        failures.append(f"{name}: {key} {value:.4f} exceeds {limit:.4f}")
            if max_latency_increase is not None:
                before = row["baseline"]["latency"].get("wall_ms", {})
                after = row["candidate"]["latency"].get("wall_ms", {})
                if (before.get("p95") is None or after.get("p95") is None
                        or before.get("p95") <= 0 or before.get("samples") != after.get("samples")):
                    skipped.append(f"{name}: comparable p95 wall latency unavailable")
                elif after["p95"] > before["p95"] * (1 + max_latency_increase):
                    failures.append(f"{name}: p95 wall latency exceeds relative regression tolerance")
    return {"experiment_id": experiment["experiment_id"], "baseline_id": baseline["experiment_id"] if baseline else None,
            "scope": "hard_assertions_and_requested_regression_metrics",
            "require_judged": require_judged,
            "semantic_verdicts": {row["variant"]: row["verdicts"] for row in summarize(experiment)["rows"]
                                  if row["dataset"] == "all"},
            "status": "failed" if failures else "skipped" if skipped else "passed",
            "failures": failures, "skipped": skipped}
