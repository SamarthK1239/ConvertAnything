import fcntl
import logging
import shutil
import signal
import time
from collections.abc import Callable
from pathlib import Path

from convertanything import db
from convertanything.config import Cancelled, ConversionError, Settings
from convertanything.converters.base import Options
from convertanything.converters.registry import CONVERTERS
from convertanything.processes import Context

logger = logging.getLogger(__name__)


def workspace(settings: Settings, job_id: str) -> Path:
    # Only IDs obtained from the database are used here.
    return (settings.data_dir / "jobs" / job_id).resolve()


def execute(settings: Settings, job: db.Job, stopping: Callable[[], bool] | None = None) -> None:
    root = workspace(settings, job.id)
    ctx = Context(settings, job.id, root)
    if stopping is not None:
        ctx.stopping = stopping
    try:
        converter = CONVERTERS[job.converter]
        options = Options.model_validate_json(job.options)
        temporary = root / f"result.partial.{converter.output}"
        converter.run(root / "source", temporary, options, ctx)
        ctx.check()
        temporary.replace(root / f"result.{converter.output}")
        db.finish(settings, job.id, "succeeded", warnings=list(dict.fromkeys(ctx.warnings)))
    except Cancelled as exc:
        db.finish(settings, job.id, "cancelled", str(exc))
    except ConversionError as exc:
        logger.warning("Job %s failed: %s", job.id, type(exc).__name__)
        db.finish(settings, job.id, "failed", str(exc))
    except Exception as exc:
        # Isolate a failed plugin/job; never turn an unexpected exception into success.
        logger.error("Unexpected error in job %s: %s", job.id, type(exc).__name__)
        db.finish(settings, job.id, "failed", "Unexpected processing error. Check worker logs.")
    finally:
        for directory in ("tmp", "bundle", "standalone", "prepared", "download"):
            target = root / directory
            if target.is_dir():
                shutil.rmtree(target)


def cleanup(settings: Settings) -> None:
    now = time.time()
    with db.connection(settings) as connection:
        connection.execute("BEGIN IMMEDIATE")
        rows = connection.execute(
            "SELECT id FROM jobs WHERE finished<? "
            "AND NOT EXISTS(SELECT 1 FROM leases WHERE job_id=jobs.id)",
            (now - settings.retention_seconds,),
        ).fetchall()
        for row in rows:
            target = workspace(settings, row["id"])
            if target.is_dir():
                shutil.rmtree(target)
            connection.execute("DELETE FROM jobs WHERE id=?", (row["id"],))
        connection.execute("DELETE FROM batches WHERE id NOT IN (SELECT batch_id FROM jobs)")
        known = {row["id"] for row in connection.execute("SELECT id FROM jobs")}
        connection.commit()
    for path in (settings.data_dir / "jobs").iterdir():
        if path.is_dir() and path.name not in known and path.stat().st_mtime < now - 3600:
            shutil.rmtree(path)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    settings = Settings()
    db.initialize(settings)
    stopping = False

    def stop(signum: int, frame: object) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    # This deployment deliberately supports one worker, including across container restarts.
    with (settings.data_dir / "worker.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with db.connection(settings) as connection:
            connection.execute(
                "UPDATE jobs SET state='failed',stage='Failed',finished=?,error=? "
                "WHERE state='running'",
                (time.time(), "Worker was interrupted. Retry explicitly."),
            )
            connection.commit()
        while not stopping:
            (settings.data_dir / "worker-heartbeat").write_text(str(time.time()))
            cleanup(settings)
            job = db.claim(settings)
            if job:
                execute(settings, job, lambda: stopping)
            else:
                time.sleep(1)


if __name__ == "__main__":
    main()
