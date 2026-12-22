"""Read-only Streamlit dashboard for persisted AgentBench experiments."""

import os
import sqlite3
from pathlib import Path

import pandas as pd
import streamlit as st

from voiceresolve.agentbench.results import compare, gate, summarize
from voiceresolve.agentbench.store import DEFAULT_STORE, ResultStore


def percent(value):
    return f"{value:.1%}" if value is not None else "—"


def millis(row, key):
    value = row["latency"].get(key, {})
    p95 = value.get("p95")
    return f"{p95:,.0f} ms (n={value['samples']})" if p95 is not None else "—"


def main():
    st.set_page_config(page_title="VoiceResolve AgentBench", page_icon="🎙️", layout="wide")
    st.title("AgentBench")
    st.caption("VoiceResolve · Local evaluation results")
    path = Path(os.environ.get("AGENTBENCH_STORE", str(DEFAULT_STORE)))
    st.sidebar.header("Experiments")
    st.sidebar.caption(str(path))
    try:
        store = ResultStore(path, readonly=True)
        experiments = store.list()
    except (ValueError, OSError, sqlite3.DatabaseError):
        st.info("No result store found. Run an AgentBench experiment first.")
        return
    if not experiments:
        st.info("The result store has no experiments yet.")
        return
    options = {item["experiment_id"]: item for item in experiments}
    experiment_id = st.sidebar.selectbox(
        "Experiment", list(options), format_func=lambda key: (
            f"{options[key]['name']} · {options[key]['created_at'][:19]} · {key[:8]}"
        ),
    )
    experiment = store.load(experiment_id)
    summary = summarize(experiment)
    decision = gate(experiment)
    st.subheader(experiment["name"])
    st.caption(f"{experiment['split']} split  ·  {experiment['adapter']}  ·  "
               f"{experiment['providers']} providers  ·  {experiment['status']} ledger")
    overall = [row for row in summary["rows"] if row["dataset"] == "all"]
    count = sum(row["turns"] for row in overall)
    passed = sum(row["assertions"].get("passed", 0) for row in overall)
    unjudged = sum(row["verdicts"].get("unjudged", 0) for row in overall)
    columns = st.columns(4)
    columns[0].metric("Turns recorded", count)
    columns[1].metric("Hard checks passed", f"{passed}/{count}")
    columns[2].metric("Semantic unjudged", unjudged)
    columns[3].metric("External spend", f"${sum(row['external_cost_usd'] for row in overall):.2f}")
    if decision["status"] == "passed":
        st.success("Hard regression gate passed")
    elif decision["status"] == "failed":
        st.error("Hard regression gate failed")
    else:
        st.warning("Hard regression gate incomplete")
    if decision["failures"] or decision["skipped"]:
        with st.expander("Gate details"):
            for finding in decision["failures"] + decision["skipped"]:
                st.write(finding)

    st.subheader("Configuration results")
    variants = st.multiselect("Variants", [item["name"] for item in experiment["variants"]],
                              default=[item["name"] for item in experiment["variants"]])
    rows = [row for row in summary["rows"] if row["variant"] in variants]
    table = [{
        "Variant": row["variant"], "Dataset": row["dataset"],
        "Turns": row["turns"], "Hard failed": row["assertions"].get("failed", 0),
        "Semantic passed": row["verdicts"].get("passed", 0), "Unjudged": row["verdicts"].get("unjudged", 0),
        "WER": percent(row["wer"]), "CER": percent(row["cer"]),
        "Transcript samples": row["transcript_samples"], "P95 wall": millis(row, "wall_ms"),
        "P95 first received audio": millis(row, "endpoint_to_probe_audio_ms"),
        "Runtime prompt tokens": row["runtime_usage"]["prompt_tokens"],
        "Runtime completion tokens": row["runtime_usage"]["completion_tokens"],
        "External USD": row["external_cost_usd"],
    } for row in rows]
    if table:
        st.dataframe(table, hide_index=True, use_container_width=True)
    measured = [row for row in rows if row["dataset"] == "all" and row["wer"] is not None]
    if measured:
        chart = pd.DataFrame([{"Variant": row["variant"], "WER (%)": row["wer"] * 100,
                               "CER (%)": row["cer"] * 100} for row in measured]).set_index("Variant")
        st.bar_chart(chart)
    elif experiment["providers"] == "fake":
        st.caption("Fake-provider results measure the evaluation wiring; transcript quality is unavailable.")

    if len(experiment["variants"]) > 1:
        st.subheader("Matched comparison")
        comparison = compare(experiment)
        st.dataframe([{"Variant": row["variant"], "Reference": row["baseline_variant"],
                       "Matched turns": row["matched_turns"], "Complete": row["complete_match"],
                       "WER change": percent(row["wer_delta"]), "CER change": percent(row["cer_delta"]),
                       "New hard failures": len(row["new_hard_failures"])}
                      for row in comparison["rows"] if row["variant"] in variants], hide_index=True,
                     use_container_width=True)

    st.subheader("Turn inspector")
    entries = {}
    for run in experiment["runs"]:
        if run["variant"] not in variants or not run.get("report"):
            continue
        for case in run["report"]["items"]:
            for turn in case["turns"]:
                key = f"{run['variant']} / {run['dataset_id']}@{run['version']} / {case['case_id']} / {turn['index']}"
                entries[key] = (case, turn)
    language = st.selectbox("Language", ["All", "en", "hi", "hinglish"])
    only_failures = st.checkbox("Show hard or semantic failures only")
    filtered = {key: value for key, value in entries.items()
                if (language == "All" or value[0]["language"] == language)
                and (not only_failures or value[1]["verdict"] in {"failed", "unverified"})}
    if filtered:
        key = st.selectbox("Case and turn", list(filtered))
        case, turn = filtered[key]
        st.write(f"Execution: {turn['status']} · Hard checks: {turn['assertions']['status']} · Verdict: {turn['verdict']}")
        left, right = st.columns(2)
        left.markdown("**Transcript**")
        left.write(turn.get("transcript") or "—")
        right.markdown("**Reply**")
        right.write(turn.get("reply") or "—")
        checks = turn["assertions"]["checks"]
        if checks:
            st.dataframe(checks, hide_index=True, use_container_width=True)
        with st.expander("Latency, usage and judge"):
            st.json({"latency": turn.get("latency"), "usage": turn.get("usage"), "judge": turn.get("judge")})
        with st.expander("Correlated trace"):
            st.json(turn.get("trace"))
    else:
        st.info("No turns match the current selection.")
    with st.expander("Experiment provenance and settings"):
        st.json({key: experiment.get(key) for key in ("experiment_id", "created_at", "provenance", "datasets",
                                                     "variants", "judge", "admission")})


if __name__ == "__main__":
    main()
