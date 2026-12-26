"""Local SQLite experiment ledger. Full replay artifacts are retained per run."""

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3

from ..privacy import sanitized

DEFAULT_STORE = Path("output/agentbench/results.sqlite3")


class ResultStore:
    def __init__(self, path: Path | str = DEFAULT_STORE, *, readonly: bool = False):
        self.path = Path(path).resolve()
        self.readonly = readonly
        if readonly:
            if not self.path.is_file():
                raise ValueError(f"No result database at {self.path}")
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS experiments (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('running','completed','interrupted')),
                    manifest TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runs (
                    experiment_id TEXT NOT NULL REFERENCES experiments(id),
                    variant TEXT NOT NULL,
                    dataset_id TEXT NOT NULL,
                    version TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('completed','skipped','failed')),
                    artifact TEXT NOT NULL,
                    PRIMARY KEY(experiment_id, variant, dataset_id, version)
                );
            """)

    @contextmanager
    def connect(self):
        target = self.path.as_uri() + "?mode=ro" if self.readonly else str(self.path)
        db = sqlite3.connect(target, uri=self.readonly, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys = ON")
            with db:
                yield db
        finally:
            db.close()

    def start(self, manifest: dict) -> None:
        with self.connect() as db:
            db.execute("INSERT INTO experiments VALUES (?, ?, ?, 'running', ?)",
                       (manifest["experiment_id"], sanitized(manifest["name"]), manifest["created_at"],
                        json.dumps(sanitized(manifest), ensure_ascii=False)))

    def save_run(self, experiment_id: str, run: dict) -> None:
        with self.connect() as db:
            state = db.execute("SELECT status FROM experiments WHERE id=?", (experiment_id,)).fetchone()
            if state is None or state["status"] != "running":
                raise ValueError("Runs can only be added to an active experiment")
            db.execute("INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?)",
                       (experiment_id, run["variant"], run["dataset_id"], run["version"],
                        run["status"], json.dumps(sanitized(run), ensure_ascii=False, allow_nan=False)))

    def finish(self, experiment_id: str, *, interrupted: bool = False) -> None:
        with self.connect() as db:
            row = db.execute("UPDATE experiments SET status=? WHERE id=? AND status='running'",
                             ("interrupted" if interrupted else "completed", experiment_id))
            if row.rowcount != 1:
                raise ValueError("Experiment is not active")

    def list(self) -> list[dict]:
        with self.connect() as db:
            rows = db.execute("""
                SELECT e.id AS experiment_id, e.name, e.created_at, e.status,
                       COUNT(r.experiment_id) AS stored_runs
                FROM experiments e LEFT JOIN runs r ON e.id=r.experiment_id
                GROUP BY e.id ORDER BY e.created_at DESC, e.id DESC
            """).fetchall()
        return [dict(row) for row in rows]

    def load(self, experiment_id: str = "latest") -> dict:
        with self.connect() as db:
            if experiment_id == "latest":
                row = db.execute("SELECT * FROM experiments ORDER BY created_at DESC, id DESC LIMIT 1").fetchone()
            else:
                row = db.execute("SELECT * FROM experiments WHERE id=?", (experiment_id,)).fetchone()
            if row is None:
                raise ValueError(f"Unknown experiment: {experiment_id}")
            runs = db.execute("SELECT artifact FROM runs WHERE experiment_id=? ORDER BY rowid",
                              (row["id"],)).fetchall()
        # Protect exports of older unmasked ledgers as well as new writes.
        return sanitized({**json.loads(row["manifest"]), "status": row["status"],
                          "runs": [json.loads(run["artifact"]) for run in runs]})
