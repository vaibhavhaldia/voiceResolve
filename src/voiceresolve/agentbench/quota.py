"""Local AgentBench admission control with a shared, durable UTC quota ledger."""

from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from pathlib import Path
import sqlite3
from uuid import uuid4

from ..config import Settings

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_QUOTA_STORE = (PROJECT_ROOT if (PROJECT_ROOT / "pyproject.toml").is_file() else Path.cwd()) / "output/agentbench/quota.sqlite3"
MICROS = Decimal(1_000_000)


class AdmissionDenied(ValueError):
    """A workload cannot be started under the configured limits."""


@dataclass(frozen=True)
class Workload:
    operation: str
    cases: int
    turns: int
    quota_cases: int
    runtime_llm_calls_upper_bound: int
    judge_calls_upper_bound: int
    external_cost_usd: Decimal | None = Decimal("0")

    def __post_init__(self):
        counts = (self.cases, self.turns, self.quota_cases,
                  self.runtime_llm_calls_upper_bound, self.judge_calls_upper_bound)
        if (any(type(count) is not int or count < 0 for count in counts)
                or self.quota_cases > self.cases or self.cases > self.turns
                or max(self.runtime_llm_calls_upper_bound, self.judge_calls_upper_bound) > self.turns):
            raise ValueError("Invalid evaluation workload counts")

    @classmethod
    def replay(cls, operation: str, cases, *, providers: str, judge: bool, variants: int = 1):
        count = len(cases) * variants
        turns = sum(len(case.turns) for case in cases) * variants
        return cls(operation, count, turns, count if providers == "local" or judge else 0,
                   turns if providers == "local" else 0, turns if judge else 0)

    @classmethod
    def calibration(cls, count: int):
        return cls("calibrate", count, count, count, 0, count)

    def report(self) -> dict:
        return {
            "operation": self.operation, "selected_case_executions": self.cases,
            "selected_turns": self.turns, "quota_case_executions": self.quota_cases,
            "runtime_llm_calls_upper_bound": self.runtime_llm_calls_upper_bound,
            "judge_calls_upper_bound": self.judge_calls_upper_bound,
            "estimated_external_cost_usd": (str(self.external_cost_usd)
                                            if self.external_cost_usd is not None else None),
            "estimated_local_compute_cost_usd": None,
        }


def _usd(micros: int) -> str:
    return format(Decimal(micros) / MICROS, "f")


def _estimate_micros(value: Decimal | None) -> int | None:
    if value is None or not value.is_finite() or value < 0:
        return None
    return int((value * MICROS).to_integral_value(rounding=ROUND_CEILING))


class QuotaLedger:
    """Reserve entire admitted real-provider workloads before invoking providers.

    Failed or interrupted reservations count towards the UTC day of admission.
    The database is separate from experiment results and shared by CLI entry
    points, regardless of the selected result store.
    """

    def __init__(self, path: Path | None = None, *, clock=None):
        self.path = Path(path if path is not None else DEFAULT_QUOTA_STORE).resolve()
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def _now(self):
        return self.clock().astimezone(timezone.utc)

    def _totals(self, db, now: datetime, settings: Settings) -> dict:
        day = now.date().isoformat()
        month = day[:7]
        cases, spend = 0, 0
        reservations = {}
        if db is not None:
            cases = db.execute("SELECT COALESCE(SUM(quota_cases),0) FROM reservations WHERE utc_day=?",
                               (day,)).fetchone()[0]
            spend = db.execute("SELECT COALESCE(SUM(external_micros),0) FROM reservations WHERE utc_month=?",
                               (month,)).fetchone()[0]
            reservations = dict(db.execute("SELECT status,COUNT(*) FROM reservations WHERE utc_day=? GROUP BY status",
                                           (day,)).fetchall())
        budget = int((settings.monthly_external_budget_usd * MICROS).to_integral_value(rounding=ROUND_FLOOR))
        return {
            "utc_day": day, "utc_month": month, "daily_case_limit": settings.eval_daily_case_limit,
            "daily_cases_reserved": cases, "daily_cases_remaining": max(0, settings.eval_daily_case_limit - cases),
            "monthly_external_budget_usd": _usd(budget),
            "monthly_external_reserved_usd": _usd(spend),
            "monthly_external_remaining_usd": _usd(max(0, budget - spend)),
            "daily_reservations": reservations,
        }

    def status(self, settings: Settings) -> dict:
        settings.validate_local_policy()
        now = self._now()
        if not self.path.exists():
            return self._totals(None, now, settings)
        try:
            with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=10)) as db:
                db.execute("BEGIN")
                return self._totals(db, now, settings)
        except sqlite3.Error:
            raise AdmissionDenied("Quota ledger is unavailable or invalid") from None

    def _decision(self, workload: Workload, totals: dict, problems: tuple[str, ...]) -> dict:
        reasons = list(problems)
        micros = _estimate_micros(workload.external_cost_usd)
        if micros is None:
            reasons.append("external_cost_estimate_unavailable")
        elif Decimal(_usd(micros)) > Decimal(totals["monthly_external_remaining_usd"]):
            reasons.append("monthly_external_spend_limit_exceeded")
        if workload.quota_cases > totals["daily_cases_remaining"]:
            reasons.append("daily_case_quota_exceeded")
        return {"allowed": not reasons, "reasons": reasons, "workload": workload.report(), "quota": totals}

    def preview(self, settings: Settings, workload: Workload, *, problems: tuple[str, ...] = ()) -> dict:
        return self._decision(workload, self.status(settings), problems)

    def _reserve(self, settings: Settings, workload: Workload, problems: tuple[str, ...]) -> dict:
        settings.validate_local_policy()
        if workload.quota_cases == 0 and workload.external_cost_usd == Decimal("0"):
            decision = self.preview(settings, workload, problems=problems)
            if not decision["allowed"]:
                raise AdmissionDenied(", ".join(decision["reasons"]))
            return {**decision, "reservation_id": None}
        # Check configuration/readiness before creating a ledger. Recheck balances
        # atomically under the write lock; a dry run is only an advisory snapshot.
        if problems:
            raise AdmissionDenied(", ".join(problems))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
                db.execute("""
                    CREATE TABLE IF NOT EXISTS reservations (
                        id TEXT PRIMARY KEY,
                        operation TEXT NOT NULL,
                        admitted_at TEXT NOT NULL,
                        utc_day TEXT NOT NULL,
                        utc_month TEXT NOT NULL,
                        quota_cases INTEGER NOT NULL CHECK(quota_cases >= 0),
                        external_micros INTEGER NOT NULL CHECK(external_micros >= 0),
                        status TEXT NOT NULL CHECK(status IN ('reserved','completed','interrupted'))
                    )
                """)
                db.execute("BEGIN IMMEDIATE")
                now = self._now()
                totals = self._totals(db, now, settings)
                decision = self._decision(workload, totals, problems)
                if not decision["allowed"]:
                    raise AdmissionDenied(", ".join(decision["reasons"]))
                reservation_id = uuid4().hex
                db.execute("INSERT INTO reservations VALUES (?, ?, ?, ?, ?, ?, ?, 'reserved')",
                           (reservation_id, workload.operation, now.isoformat(), totals["utc_day"],
                            totals["utc_month"], workload.quota_cases,
                            _estimate_micros(workload.external_cost_usd)))
                return {**decision, "reservation_id": reservation_id,
                        "quota_after_reservation": self._totals(db, now, settings)}
        except sqlite3.Error:
            raise AdmissionDenied("Quota ledger is unavailable or invalid") from None

    def _finish(self, reservation_id: str, status: str) -> None:
        try:
            with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
                updated = db.execute("UPDATE reservations SET status=? WHERE id=? AND status='reserved'",
                                     (status, reservation_id))
                if updated.rowcount != 1:
                    raise AdmissionDenied("Quota reservation is unavailable")
        except sqlite3.Error:
            raise AdmissionDenied("Quota reservation could not be finalized") from None

    @contextmanager
    def admit(self, settings: Settings, workload: Workload, *, problems: tuple[str, ...] = ()):
        decision = self._reserve(settings, workload, problems)
        reservation_id = decision["reservation_id"]
        try:
            yield decision
        except BaseException:
            if reservation_id:
                self._finish(reservation_id, "interrupted")
            raise
        else:
            if reservation_id:
                self._finish(reservation_id, "completed")


def model_problems(*models: str) -> tuple[str, ...]:
    """Reject known cloud model tags without contacting Ollama."""
    from ..providers.ollama import is_cloud_model
    return ("cloud_model_disabled",) if any(is_cloud_model(model) for model in models) else ()
