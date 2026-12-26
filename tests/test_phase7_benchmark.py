import asyncio
import json
import sys
from types import SimpleNamespace

import pytest

from voiceresolve.agentbench import benchmark


def test_counterbalanced_pairs_keep_errors_out_of_delta_and_secrets_out_of_report():
    order = []

    async def measure(case, arm):
        order.append((case.case_id, arm))
        if case.case_id == "b" and arm == "second":
            raise RuntimeError("private failure detail")
        return {"passed": case.case_id == "a", "tools": 2, "prompt_tokens": None}

    result = asyncio.run(benchmark.paired([SimpleNamespace(case_id=x) for x in "ab"],
                                          ("first", "second"), measure))
    assert order == [("a", "first"), ("a", "second"), ("b", "second"), ("b", "first")]
    assert result["complete_pairs"] == 1
    assert result["summary"]["second"]["n"] == 2
    assert result["summary"]["second"]["passed"] == 1
    assert result["summary"]["second"]["errors"] == 1
    assert result["summary"]["first"]["tools"] == 4
    assert "prompt_tokens" not in result["summary"]["first"]
    assert "private failure detail" not in json.dumps(result)


@pytest.mark.parametrize("suite,count", [("voice", 8), ("workflow", 0), ("retrieval", 4), ("agents", 8)])
def test_preview_never_admits_or_runs(suite, count, monkeypatch, capsys, tmp_path):
    ledger = benchmark.QuotaLedger(tmp_path / "ledger.db")
    monkeypatch.setattr(benchmark, "QuotaLedger", lambda: ledger)
    monkeypatch.setattr(sys, "argv", ["benchmark", suite, "--dry-run"])
    monkeypatch.setattr(benchmark.Settings, "from_env", lambda: benchmark.Settings())
    assert benchmark.main() == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["admission"]["workload"]["quota_case_executions"] == count
    assert not ledger.path.exists()
    assert preview["release"] == "human_review_required"


def test_dense_override_is_scoped():
    assert benchmark.workflow("dense") is benchmark.DenseWorkflow
    assert benchmark.workflow("single") is benchmark.BusinessWorkflow
    with pytest.raises(ValueError):
        benchmark.summarize([])


def test_measured_scorecard_has_matched_observations_and_reproducible_totals():
    from pathlib import Path

    data = json.loads((Path(__file__).resolve().parents[1] / "docs/phase7-benchmarks.json").read_text())
    assert set(data) == {"voice", "workflow", "retrieval", "agents"}
    assert sum(r["workload"]["quota_case_executions"] for r in data.values()) == 20
    for report in data.values():
        assert report["release"] == "human_review_required"
        for comparison in report["comparisons"].values():
            rows = comparison["observations"]
            assert benchmark.summarize(rows) == comparison["summary"]
            assert all(not {"reply", "transcript", "token", "credentials", "request_id"} & row.keys()
                       for row in rows)
            for arm in comparison["arms"]:
                ids = [row["case_id"] for row in rows if row["arm"] == arm]
                assert len(ids) == len(set(ids)) == comparison["complete_pairs"]
                assert ids == [row["case_id"] for row in rows if row["arm"] == comparison["arms"][0]]
