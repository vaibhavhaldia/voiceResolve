import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
from threading import Barrier

import pytest

from voiceresolve.agentbench import quota as quota_module
from voiceresolve.agentbench.experiment import preview_experiment, run_experiment
from voiceresolve.agentbench.quota import AdmissionDenied, QuotaLedger, Workload
from voiceresolve.agentbench.registry import DatasetRegistry
from voiceresolve.agentbench.store import ResultStore
from voiceresolve.config import Settings

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = DatasetRegistry(ROOT / "datasets")
CONFIG = ROOT / "config/agentbench"


def workload(count=1, operation="replay"):
    return Workload(operation, count, count, count, count, 0)


def test_read_only_preview_and_persistent_reservation(tmp_path):
    path = tmp_path / "nested" / "quota.sqlite3"
    ledger = QuotaLedger(path)
    settings = Settings(eval_daily_case_limit=2)
    preview = ledger.preview(settings, workload(2))
    assert preview["allowed"] and preview["quota"]["daily_cases_reserved"] == 0
    assert not path.parent.exists()
    with ledger.admit(settings, workload(2)) as admission:
        assert admission["reservation_id"]
        assert admission["quota_after_reservation"]["daily_cases_remaining"] == 0
        assert QuotaLedger(path).status(settings)["daily_reservations"] == {"reserved": 1}
    assert QuotaLedger(path).status(settings)["daily_reservations"] == {"completed": 1}
    with pytest.raises(AdmissionDenied, match="daily_case_quota_exceeded"):
        with QuotaLedger(path).admit(settings, workload()):
            pytest.fail("Provider invocation escaped the quota")


def test_failed_reservations_count_and_utc_day_reset(tmp_path):
    now = [datetime(2026, 12, 31, 23, 59, tzinfo=timezone.utc)]
    ledger = QuotaLedger(tmp_path / "quota.sqlite3", clock=lambda: now[0])
    settings = Settings(eval_daily_case_limit=1)
    with pytest.raises(RuntimeError, match="provider failed"):
        with ledger.admit(settings, workload()):
            raise RuntimeError("provider failed")
    assert ledger.status(settings)["daily_reservations"] == {"interrupted": 1}
    assert not ledger.preview(settings, workload())["allowed"]
    now[0] += timedelta(minutes=2)
    status = ledger.status(settings)
    assert status["utc_day"] == "2027-01-01"
    assert status["utc_month"] == "2027-01"
    assert status["daily_cases_remaining"] == 1
    with ledger.admit(settings, workload()):
        pass
    assert ledger.status(settings)["daily_cases_reserved"] == 1


def test_atomic_concurrent_admissions(tmp_path):
    path = tmp_path / "quota.sqlite3"
    settings = Settings(eval_daily_case_limit=1)
    barrier = Barrier(2)

    def attempt():
        barrier.wait(timeout=5)
        try:
            with QuotaLedger(path).admit(settings, workload()):
                return "admitted"
        except AdmissionDenied as error:
            assert "daily_case_quota_exceeded" in str(error)
            return "blocked"

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: attempt(), range(2)))
    assert sorted(results) == ["admitted", "blocked"]
    assert QuotaLedger(path).status(settings)["daily_cases_reserved"] == 1


def test_zero_spend_limit_and_unknown_estimates_rejected(tmp_path):
    ledger = QuotaLedger(tmp_path / "quota.sqlite3")
    settings = Settings()
    paid = replace(workload(), external_cost_usd=Decimal("0.0000001"))
    unknown = replace(workload(), external_cost_usd=None)
    for request, reason in ((paid, "monthly_external_spend_limit_exceeded"),
                            (unknown, "external_cost_estimate_unavailable")):
        assert reason in ledger.preview(settings, request)["reasons"]
        with pytest.raises(AdmissionDenied, match=reason):
            with ledger.admit(settings, request):
                pytest.fail("Unbudgeted evaluation ran")
    status = ledger.status(settings)
    assert status["monthly_external_reserved_usd"] == "0"
    assert status["daily_cases_reserved"] == 0
    with pytest.raises(ValueError, match="External operations"):
        Settings(monthly_external_budget_usd=Decimal("1"))


def test_zero_daily_limit_allows_fake_and_charges_local_judge(tmp_path):
    dataset = REGISTRY.load("voice-en")
    cases = [dataset.cases[0]]
    ledger = QuotaLedger(tmp_path / "quota.sqlite3")
    settings = Settings(eval_daily_case_limit=0)
    fake = Workload.replay("replay", cases, providers="fake", judge=False)
    judged = Workload.replay("replay", cases, providers="fake", judge=True, variants=2)
    with ledger.admit(settings, fake) as admission:
        assert admission["reservation_id"] is None
    assert not ledger.path.exists()
    assert judged.quota_cases == 2
    assert judged.runtime_llm_calls_upper_bound == 0 and judged.judge_calls_upper_bound == 2
    assert not ledger.preview(settings, judged)["allowed"]
    with pytest.raises(ValueError):
        Settings(eval_daily_case_limit=-1)


def test_experiment_preview_matches_all_variants(tmp_path):
    settings = Settings(eval_daily_case_limit=6)
    ledger = QuotaLedger(tmp_path / "quota.sqlite3")
    result = preview_experiment(CONFIG / "context-comparison.json", REGISTRY, settings, ledger)
    assert result["dry_run"] and result["admission"]["allowed"]
    assert result["admission"]["workload"]["quota_case_executions"] == 6
    assert result["admission"]["workload"]["runtime_llm_calls_upper_bound"] == 12
    assert not ledger.path.exists()


def test_cli_dry_runs_never_construct_providers_or_store(tmp_path, monkeypatch, capsys):
    from voiceresolve.agentbench.__main__ import main
    from voiceresolve.agentbench.replay import Replay
    from voiceresolve.agentbench.judge import ModelJudge

    ledger = tmp_path / "quota.sqlite3"
    result_db = tmp_path / "results.sqlite3"
    monkeypatch.setattr(quota_module, "DEFAULT_QUOTA_STORE", ledger)
    monkeypatch.setenv("EVAL_DAILY_CASE_LIMIT", "20")
    monkeypatch.setattr(Replay, "__init__", lambda *args, **kwargs: pytest.fail("replay provider constructed"))
    monkeypatch.setattr(ModelJudge, "__init__", lambda *args, **kwargs: pytest.fail("judge constructed"))
    prefix = ["agentbench", "--root", str(ROOT / "datasets"), "--store", str(result_db)]
    for args, count in [
        (["replay", "voice-en", "--case", "en-refund-status", "--providers", "local", "--dry-run"], 1),
        (["calibrate", "--dry-run"], 12),
        (["experiment", str(CONFIG / "local-held-out.json"), "--dry-run"], 15),
    ]:
        monkeypatch.setattr("sys.argv", prefix + args)
        main()
        result = json.loads(capsys.readouterr().out)
        assert result["dry_run"] and result["admission"]["allowed"]
        assert result["admission"]["workload"]["quota_case_executions"] == count
    assert not ledger.exists() and not result_db.exists()


def test_cli_shared_quota_across_result_stores_and_calibration(tmp_path, monkeypatch, capsys):
    from voiceresolve.agentbench.__main__ import main
    from voiceresolve.agentbench.replay import Replay
    from voiceresolve.agentbench.judge import ModelJudge

    path = tmp_path / "quota.sqlite3"
    monkeypatch.setattr(quota_module, "DEFAULT_QUOTA_STORE", path)
    monkeypatch.setenv("EVAL_DAILY_CASE_LIMIT", "13")
    calls = []

    async def calibrated(self, review=None):
        calls.append("calibrate")
        return {"summary": {"qualified": True}}

    async def replayed(self, dataset, cases):
        calls.append("replay")
        return {"statuses": {"completed": 1}, "metrics": {"turns": 1}, "assertions": {"passed": 1}}

    monkeypatch.setattr(ModelJudge, "calibrate", calibrated)
    monkeypatch.setattr(Replay, "run", replayed)
    prefix = ["agentbench", "--root", str(ROOT / "datasets")]
    monkeypatch.setattr("sys.argv", prefix + ["--store", str(tmp_path / "a.sqlite3"), "calibrate"])
    main()
    assert json.loads(capsys.readouterr().out)["admission"]["workload"]["quota_case_executions"] == 12
    command = ["replay", "voice-en", "--case", "en-refund-status", "--providers", "local"]
    monkeypatch.setattr("sys.argv", prefix + ["--store", str(tmp_path / "b.sqlite3")] + command)
    main()
    assert json.loads(capsys.readouterr().out)["admission"]["quota_after_reservation"]["daily_cases_remaining"] == 0
    monkeypatch.setattr("sys.argv", prefix + ["--store", str(tmp_path / "c.sqlite3")] + command)
    with pytest.raises(SystemExit, match="daily_case_quota_exceeded"):
        main()
    assert calls == ["calibrate", "replay"]
    assert QuotaLedger(path).status(Settings(eval_daily_case_limit=13))["daily_cases_reserved"] == 13


def test_cloud_dry_run_and_real_execution_denied(tmp_path, monkeypatch, capsys):
    from voiceresolve.agentbench.__main__ import main

    path = tmp_path / "quota.sqlite3"
    monkeypatch.setattr(quota_module, "DEFAULT_QUOTA_STORE", path)
    monkeypatch.setenv("VOICE_LLM_MODEL", "test:cloud")
    prefix = ["agentbench", "--root", str(ROOT / "datasets"),
              "replay", "voice-en", "--case", "en-refund-status", "--providers", "local"]
    monkeypatch.setattr("sys.argv", prefix + ["--dry-run"])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 1
    assert json.loads(capsys.readouterr().out)["admission"]["reasons"] == ["cloud_model_disabled"]
    monkeypatch.setattr("sys.argv", prefix)
    with pytest.raises(SystemExit, match="cloud_model_disabled"):
        main()
    assert not path.exists()


def test_experiment_reservation_is_all_or_nothing(tmp_path, monkeypatch):
    from voiceresolve.agentbench.replay import Replay

    quota = QuotaLedger(tmp_path / "quota.sqlite3")
    settings = Settings(eval_daily_case_limit=6)
    store = ResultStore(tmp_path / "results.sqlite3")
    calls = []

    async def replayed(self, dataset, cases):
        calls.append(len(cases))
        return {}

    monkeypatch.setattr(Replay, "run", replayed)
    experiment = asyncio.run(run_experiment(CONFIG / "context-comparison.json", REGISTRY, store,
                                            settings, quota=quota))
    assert experiment["admission"]["reservation_id"]
    assert calls == [3, 3]
    assert quota.status(settings)["daily_cases_remaining"] == 0
    with pytest.raises(AdmissionDenied, match="daily_case_quota_exceeded"):
        asyncio.run(run_experiment(CONFIG / "context-comparison.json", REGISTRY, store, settings, quota=quota))
    assert len(store.list()) == 1 and calls == [3, 3]


def test_real_experiment_missing_credentials_preserves_skip_without_charge(tmp_path, monkeypatch):
    path = tmp_path / "plan.json"
    plan = json.loads((CONFIG / "local-held-out.json").read_text())
    plan["adapter"] = "webrtc"
    path.write_text(json.dumps(plan))
    monkeypatch.delenv("LIVEKIT_API_KEY", raising=False)
    monkeypatch.delenv("LIVEKIT_API_SECRET", raising=False)
    monkeypatch.setenv("LIVEKIT_URL", "ws://127.0.0.1:7880")
    quota = QuotaLedger(tmp_path / "quota.sqlite3")
    settings = Settings()
    preview = preview_experiment(path, REGISTRY, settings, quota)
    assert "missing_livekit_credentials" in preview["admission"]["reasons"]
    store = ResultStore(tmp_path / "results.sqlite3")
    result = asyncio.run(run_experiment(path, REGISTRY, store, settings, quota=quota))
    assert all(run["status"] == "skipped" for run in result["runs"])
    assert result["admission"]["reservation_id"] is None
    assert not quota.path.exists()
