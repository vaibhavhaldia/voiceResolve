"""Shareable Markdown summaries from the persistent experiment artifacts."""

from .results import compare, gate, summarize


def _percent(value):
    return f"{100 * value:.2f}%" if value is not None else "—"


def _latency(row, key):
    value = row["latency"].get(key, {})
    return f"{value['p95']:.0f} ({value['samples']})" if value.get("p95") is not None else "—"


def render_report(experiment: dict) -> str:
    summary = summarize(experiment)
    decision = gate(experiment)
    all_split = all(len(spec["case_ids"]) == spec["available_split_cases"] for spec in experiment["datasets"])
    lines = [
        f"# AgentBench experiment — {experiment['name']}", "",
        f"- Experiment ID — `{experiment['experiment_id']}`",
        f"- Created (UTC) — {experiment['created_at']}",
        f"- Split — {experiment['split']} ({'all cases in selected releases' if all_split else 'selected subset'})",
        f"- Adapter and providers — {experiment['adapter']} / {experiment['providers']}",
        f"- Expected turns per variant — {summary['expected_turns_per_variant']}",
        f"- Execution ledger — {experiment['status']}",
        f"- Hard regression gate — {decision['status']}",
        f"- Git commit — `{experiment['provenance']['git_commit']}`",
        f"- Uncommitted changes at execution — {experiment['provenance']['git_dirty']}",
        f"- Source SHA-256 — `{experiment['provenance']['source_sha256']}`",
        f"- Environment — {experiment['provenance']['platform']} {experiment['provenance']['machine']}, "
        f"Python {experiment['provenance']['python']}", "",
        "## Results", "",
        "| Variant | Dataset | Turns | Hard passed | Hard failed | Semantic passed | Unjudged | Other verdicts | WER | CER | Audio samples | P95 wall ms (n) | USD external |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in summary["rows"]:
        asserts, verdicts = row["assertions"], row["verdicts"]
        lines.append(
            f"| {row['variant']} | {row['dataset']} | {row['turns']} | {asserts.get('passed',0)} | "
            f"{asserts.get('failed',0)} | {verdicts.get('passed',0)} | {verdicts.get('unjudged',0)} | "
            f"{row['turns'] - verdicts.get('passed',0) - verdicts.get('unjudged',0)} | "
            f"{_percent(row['wer'])} | {_percent(row['cer'])} | {row['transcript_samples']} | "
            f"{_latency(row, 'wall_ms')} | {row['external_cost_usd']:.2f} |"
        )
    lines.extend(["", "WER/CER are micro-averaged over available real-provider transcripts. "
                  "Fake-provider transcripts are scripted and quality rates are omitted. "
                  "P95 uses the nearest-rank calculation. Semantic unjudged results remain unresolved. "
                  "Local machine cost and physical audible latency are unmeasured.", "",
                  "## Configuration and model revisions", ""])
    for row in experiment["variants"]:
        lines.append(f"- **{row['name']}** — overrides `{row['overrides']}`.")
    for run in experiment["runs"]:
        if run.get("report"):
            models = run["report"]["models"]
            manifest_hash = run["report"]["dataset_manifest_sha256"]
            prompt_hash = run["report"]["system_prompt_sha256"]
            lines.append(f"- {run['variant']}/{run['dataset_id']}@{run['version']} — "
                         f"STT {models['stt']} (revision {models.get('stt_revision')}), "
                         f"LLM {models['llm']} (digest {models.get('llm_digest')}), "
                         f"TTS {models['tts']}; manifest `{manifest_hash}`, prompt `{prompt_hash}`.")
        else:
            lines.append(f"- {run['variant']}/{run['dataset_id']} — {run['status']}: {run.get('reason')}.")
    lines.extend(["", "## Usage and latency", "",
                  "| Variant / dataset | Runtime prompt / completion tokens | Judge prompt / completion tokens | Endpoint to synthesized audio P95 ms (n) | Endpoint to received audio P95 ms (n) |",
                  "|---|---:|---:|---:|---:|"])
    for row in summary["rows"]:
        runtime, judge = row["runtime_usage"], row["judge_usage"]
        lines.append(f"| {row['variant']} / {row['dataset']} | {runtime['prompt_tokens']} / {runtime['completion_tokens']} | "
                     f"{judge['prompt_tokens']} / {judge['completion_tokens']} | "
                     f"{_latency(row, 'endpoint_to_synthesized_audio_ms')} | "
                     f"{_latency(row, 'endpoint_to_probe_audio_ms')} |")
    lines.extend(["", "## Hard failures, unavailable results and case coverage", ""])
    for issue in decision["failures"] + decision["skipped"]:
        lines.append(f"- {issue}")
    if not decision["failures"] and not decision["skipped"]:
        lines.append("- No hard failures or unavailable checks in the selected hard-gate scope.")
    for spec in experiment["datasets"]:
        lines.append(f"- {spec['dataset_id']}@{spec['version']} — {len(spec['case_ids'])}/{spec['available_split_cases']} "
                     f"{experiment['split']} cases, {sum(map(len, spec['case_inputs'].values()))} turns.")
    if len(experiment["variants"]) > 1:
        lines.extend(["", "## Matched comparison", "",
                      "| Variant | Matched turns | Complete match | WER delta | CER delta | New hard failures |",
                      "|---|---:|---|---:|---:|---:|"])
        for row in compare(experiment)["rows"]:
            lines.append(f"| {row['variant']} | {row['matched_turns']} | {row['complete_match']} | "
                         f"{_percent(row['wer_delta'])} | {_percent(row['cer_delta'])} | {len(row['new_hard_failures'])} |")
    lines.extend(["", "Detailed turn results, assertion checks, model judge scores and event traces "
                  "are retained in the local SQLite result store for this experiment ID.", ""])
    return "\n".join(lines)
