import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sqlite3

import pytest

from voiceresolve.agentbench.experiment import resolve_plan, run_experiment
from voiceresolve.agentbench.registry import DatasetRegistry
from voiceresolve.agentbench.report import render_report
from voiceresolve.agentbench.results import compare, gate, summarize
from voiceresolve.agentbench.store import ResultStore
from voiceresolve.agentbench.schema import DatasetError
from voiceresolve.config import Settings

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config/agentbench"
REGISTRY = DatasetRegistry(ROOT / "datasets")


def run_plan(tmp_path, filename="ci-smoke.json"):
    store = ResultStore(tmp_path / "results.sqlite3")
    experiment = asyncio.run(run_experiment(CONFIG / filename, REGISTRY, store, Settings()))
    return store, experiment


def test_persistent_store_roundtrip_and_paired_variants(tmp_path):
    data = json.loads((CONFIG / "ci-smoke.json").read_text())
    data["datasets"] = data["datasets"][:1]
    data["variants"].append({"name": "alternate", "overrides": {"vad_silence_ms": 700}})
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps(data))
    store = ResultStore(tmp_path / "results.sqlite3")
    experiment = asyncio.run(run_experiment(plan, REGISTRY, store, Settings()))
    readonly = ResultStore(store.path, readonly=True)
    assert readonly.load("latest") == experiment
    assert readonly.list()[0]["stored_runs"] == 2
    assert experiment["provenance"]["source_sha256"]
    assert experiment["variants"][1]["settings"]["vad_silence_ms"] == 700
    assert experiment["datasets"][0]["manifest_sha256"]
    comparison = compare(experiment)
    assert [row["matched_turns"] for row in comparison["rows"]] == [1, 1]
    assert all(row["complete_match"] for row in comparison["rows"])
    assert all(row["wer_delta"] is None for row in comparison["rows"])
    summary = summarize(experiment)
    assert summary["rows"][0]["fixture_wer"] == 0
    assert summary["rows"][0]["wer"] is None
    assert gate(experiment)["status"] == "passed"
    assert gate(experiment, require_judged=True)["status"] == "skipped"
    with pytest.raises(ValueError, match="active"):
        store.save_run(experiment["experiment_id"], experiment["runs"][0])
    with pytest.raises(sqlite3.OperationalError):
        readonly.start({**experiment, "experiment_id": "different"})
    assert experiment["experiment_id"] in render_report(experiment)
    assert "Matched comparison" in render_report(experiment)


def test_ci_smoke_and_nightly_heldout(tmp_path):
    _, smoke = run_plan(tmp_path)
    assert gate(smoke)["status"] == "passed"
    assert summarize(smoke)["expected_turns_per_variant"] == 3
    store, nightly = run_plan(tmp_path, "nightly-held-out.json")
    assert nightly["split"] == "held_out"
    assert sum(len(spec["case_ids"]) for spec in nightly["datasets"]) == 15
    assert summarize(nightly)["expected_turns_per_variant"] == 18
    assert gate(nightly)["status"] == "passed"
    assert "all cases in selected releases" in render_report(nightly)
    assert len(store.list()) == 2
    with pytest.raises(ValueError, match="same releases"):
        compare(nightly, smoke)


def test_deliberate_failure_and_cli_nonzero(tmp_path, monkeypatch, capsys):
    from voiceresolve.agentbench.__main__ import main

    store, experiment = run_plan(tmp_path, "deliberate-regression.json")
    result = gate(experiment)
    assert result["status"] == "failed" and len(result["failures"]) == 2
    monkeypatch.setattr("sys.argv", ["agentbench", "--store", str(store.path), "gate", "latest"])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 1
    assert json.loads(capsys.readouterr().out)["status"] == "failed"


def test_plan_rejects_split_leakage_and_overrides(tmp_path):
    plan = json.loads((CONFIG / "ci-smoke.json").read_text())
    path = tmp_path / "plan.json"
    plan["datasets"][0]["cases"] = ["en-other-customer-order"]
    path.write_text(json.dumps(plan))
    with pytest.raises(DatasetError, match="members"):
        resolve_plan(path, REGISTRY, Settings())
    plan["datasets"][0]["cases"] = ["en-refund-status"]
    plan["variants"][0]["overrides"] = {"allow_paid_providers": True}
    path.write_text(json.dumps(plan))
    with pytest.raises(DatasetError, match="unsupported settings"):
        resolve_plan(path, REGISTRY, Settings())
    plan["variants"][0]["overrides"] = {}
    plan["providers"] = "local"
    path.write_text(json.dumps(plan))
    from voiceresolve.agentbench.experiment import preview_experiment
    from voiceresolve.agentbench.quota import AdmissionDenied, QuotaLedger

    quota = QuotaLedger(tmp_path / "quota.sqlite3")
    settings = Settings(eval_daily_case_limit=2)
    preview = preview_experiment(path, REGISTRY, settings, quota)
    assert preview["admission"]["reasons"] == ["daily_case_quota_exceeded"]
    assert not quota.path.exists()
    store = ResultStore(tmp_path / "bounded-results.sqlite3")
    with pytest.raises(AdmissionDenied, match="daily_case_quota_exceeded"):
        asyncio.run(run_experiment(path, REGISTRY, store, settings, quota=quota))
    assert store.list() == []


def test_skipped_credentials_and_interrupted_coverage(tmp_path, monkeypatch):
    plan = json.loads((CONFIG / "ci-smoke.json").read_text())
    plan["adapter"] = "webrtc"
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan))
    monkeypatch.delenv("LIVEKIT_API_KEY", raising=False)
    monkeypatch.delenv("LIVEKIT_API_SECRET", raising=False)
    monkeypatch.setenv("LIVEKIT_URL", "ws://127.0.0.1:7880")
    store = ResultStore(tmp_path / "results.sqlite3")
    experiment = asyncio.run(run_experiment(path, REGISTRY, store, Settings()))
    assert all(run["status"] == "skipped" for run in experiment["runs"])
    assert gate(experiment)["status"] == "skipped"
    assert gate({**experiment, "status": "interrupted", "runs": []})["status"] == "skipped"


def test_matched_wer_cer_and_latency_regression_gate(tmp_path):
    _, baseline = run_plan(tmp_path)
    # Synthetic metric mutation exercises regression logic without downloading models.
    baseline["providers"] = "local"
    for run in baseline["runs"]:
        run["report"]["providers"] = "local"
    candidate = deepcopy(baseline)
    candidate["experiment_id"] = "candidate"
    turn = candidate["runs"][0]["report"]["items"][0]["turns"][0]
    turn["transcript_metrics"]["wer"]["substitutions"] = 5
    turn["transcript_metrics"]["cer"]["substitutions"] = 10
    turn["latency"]["wall_ms"] = 1000000
    rows = compare(candidate, baseline)["rows"]
    assert rows[0]["matched_turns"] == 3
    assert rows[0]["wer_delta"] > 0 and rows[0]["cer_delta"] > 0
    result = gate(candidate, baseline=baseline, max_wer_increase=.01, max_cer_increase=.01,
                  max_latency_increase=.1)
    assert result["status"] == "failed"
    assert any("wer_delta" in finding for finding in result["failures"])
    assert any("cer_delta" in finding for finding in result["failures"])
    assert any("wall latency" in finding for finding in result["failures"])
    incomplete = deepcopy(candidate)
    incomplete["runs"].pop()
    assert gate(incomplete, baseline=baseline)["status"] != "passed"
    corrupted = deepcopy(baseline)
    corrupted["runs"][0]["report"]["dataset_manifest_sha256"] = "wrong"
    assert gate(corrupted)["status"] == "failed"


def test_dashboard_renders_saved_rows(tmp_path, monkeypatch):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    store, _ = run_plan(tmp_path)
    monkeypatch.setenv("AGENTBENCH_STORE", str(store.path))
    app = AppTest.from_file(str(ROOT / "src/voiceresolve/agentbench/dashboard.py")).run(timeout=15)
    assert not app.exception
    assert app.title[0].value == "AgentBench"
    assert app.metric[0].value == "3"
    assert app.success[0].value == "Hard regression gate passed"
    assert len(app.dataframe) >= 1
