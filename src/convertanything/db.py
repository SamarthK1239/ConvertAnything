import json
import sqlite3
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from pydantic import BaseModel

from convertanything.config import ConversionError, Settings
from convertanything.storage import tree_bytes

TERMINAL = ("succeeded", "failed", "cancelled")


class Job(BaseModel):
    id: str
    batch_id: str
    converter: str
    name: str
    options: str
    state: str
    stage: str
    error: str
    warnings: str
    created: float
    finished: float | None
    heartbeat: float
    cancel: int


@contextmanager
def connection(settings: Settings) -> Iterator[sqlite3.Connection]:
    db = sqlite3.connect(settings.database, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    try:
        yield db
    finally:
        db.close()


def initialize(settings: Settings) -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    (settings.data_dir / "jobs").mkdir(exist_ok=True)
    with connection(settings) as db:
        db.execute("PRAGMA journal_mode=WAL")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > 1:
            raise RuntimeError("Database is newer than this application")
        if version == 0:
            db.executescript(Path(__file__).with_name("schema.sql").read_text())


def get_job(settings: Settings, job_id: str) -> Job | None:
    with connection(settings) as db:
        row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return Job.model_validate(dict(row)) if row else None


def list_jobs(settings: Settings) -> list[Job]:
    with connection(settings) as db:
        return [
            Job.model_validate(dict(row))
            for row in db.execute("SELECT * FROM jobs ORDER BY created DESC LIMIT 200")
        ]


def batch_jobs(settings: Settings, batch_id: str) -> list[Job]:
    with connection(settings) as db:
        return [
            Job.model_validate(dict(row))
            for row in db.execute(
                "SELECT * FROM jobs WHERE batch_id=? ORDER BY created", (batch_id,)
            )
        ]


def enqueue(settings: Settings, batch_id: str, inputs: list[tuple[str, str, str, str]]) -> None:
    with connection(settings) as db:
        db.execute("BEGIN IMMEDIATE")
        pending = db.execute(
            "SELECT count(*) FROM jobs WHERE state IN ('queued','running')"
        ).fetchone()[0]
        if pending + len(inputs) > settings.max_queue:
            raise ConversionError("Queue is full. Wait for jobs to finish.")
        used = tree_bytes(settings.data_dir)
        if used + (pending + len(inputs)) * settings.max_job_bytes > settings.storage_bytes:
            raise ConversionError(
                "Storage budget is reserved. Wait for cleanup or increase capacity."
            )
        db.execute("INSERT INTO batches VALUES (?,?)", (batch_id, time.time()))
        db.executemany(
            "INSERT INTO jobs(id,batch_id,converter,name,options,created) VALUES(?,?,?,?,?,?)",
            [
                (job_id, batch_id, converter, name, options, time.time())
                for job_id, converter, name, options in inputs
            ],
        )
        db.commit()


def claim(settings: Settings) -> Job | None:
    with connection(settings) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT id FROM jobs WHERE state='queued' ORDER BY created LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        db.execute(
            "UPDATE jobs SET state='running', stage='Preparing', heartbeat=? WHERE id=?",
            (time.time(), row["id"]),
        )
        db.commit()
        return get_job(settings, row["id"])


def stage(settings: Settings, job_id: str, text: str) -> None:
    with connection(settings) as db:
        db.execute(
            "UPDATE jobs SET stage=?,heartbeat=? WHERE id=?",
            (text, time.time(), job_id),
        )
        db.commit()


def finish(
    settings: Settings, job_id: str, state: str, error: str = "", warnings: list[str] | None = None
) -> None:
    if state not in TERMINAL:
        raise ValueError("Invalid terminal state")
    with connection(settings) as db:
        db.execute(
            "UPDATE jobs SET state=?, stage=?, error=?, warnings=?, finished=? WHERE id=?",
            (state, state.title(), error, json.dumps(warnings or []), time.time(), job_id),
        )
        db.commit()


def cancel(settings: Settings, job_id: str) -> None:
    with connection(settings) as db:
        db.execute(
            "UPDATE jobs SET cancel=1 WHERE id=? AND state IN ('queued','running')", (job_id,)
        )
        db.execute(
            "UPDATE jobs SET state='cancelled',stage='Cancelled',finished=? "
            "WHERE id=? AND state='queued' AND cancel=1",
            (time.time(), job_id),
        )
        db.commit()


@contextmanager
def lease(settings: Settings, job_ids: list[str]) -> Iterator[None]:
    token = str(uuid.uuid4())
    with connection(settings) as db:
        db.execute("BEGIN IMMEDIATE")
        for job_id in job_ids:
            row = db.execute("SELECT finished FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not row or (
                row["finished"] is not None
                and row["finished"] + settings.retention_seconds < time.time()
            ):
                raise ConversionError("This result has expired.")
            db.execute("INSERT INTO leases VALUES(?,?,?)", (token, job_id, time.time()))
        db.commit()

    try:
        yield
    finally:
        with connection(settings) as db:
            db.execute("DELETE FROM leases WHERE token=?", (token,))
            db.commit()
