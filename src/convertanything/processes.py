import os
import signal
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from convertanything import db
from convertanything.config import Cancelled, ConversionError, Settings
from convertanything.storage import tree_bytes


@dataclass
class Context:
    settings: Settings
    job_id: str
    root: Path
    stopping: Callable[[], bool] = lambda: False
    started: float = field(default_factory=time.monotonic)
    warnings: list[str] = field(default_factory=list)

    def check(self) -> None:
        job = db.get_job(self.settings, self.job_id)
        if self.stopping() or (job and job.cancel):
            raise Cancelled("Conversion was cancelled or the worker was stopped.")
        if time.monotonic() - self.started > self.settings.job_seconds:
            raise ConversionError("Conversion exceeded its time limit.")
        size = tree_bytes(self.root)
        if size > self.settings.max_job_bytes:
            raise ConversionError("Conversion exceeded its working storage limit.")
        db.stage(self.settings, self.job_id, job.stage if job else "Preparing")

    def stage(self, name: str) -> None:
        db.stage(self.settings, self.job_id, name)
        self.check()

    def run(self, args: list[str]) -> str:
        self.check()
        chunks: deque[bytes] = deque(maxlen=32)
        notices: set[str] = set()
        env = {
            **os.environ,
            "OMP_THREAD_LIMIT": "1",
            "OPENBLAS_NUM_THREADS": "1",
            "QT_QPA_PLATFORM": "offscreen",
            "TMPDIR": str(self.root / "tmp"),
        }
        (self.root / "tmp").mkdir(exist_ok=True)
        try:
            process = subprocess.Popen(
                args,
                cwd=self.root,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except FileNotFoundError as exc:
            raise ConversionError(f"Required conversion tool is missing: {args[0]}") from exc
        assert process.stdout is not None
        stream = process.stdout

        def drain() -> None:
            previous = b""
            while chunk := stream.read(2048):
                chunks.append(chunk)
                combined = (previous + chunk).lower()
                for phrase in (
                    "tesseract took too long",
                    "timed out",
                    "timeout on",
                    "too big",
                    "skipping page",
                ):
                    if phrase.encode() in combined:
                        notices.add(phrase)
                previous = chunk[-100:]

        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        try:
            while process.poll() is None:
                self.check()
                time.sleep(0.25)
        finally:
            # A converter may leave descendants running even after its parent exits.
            try:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    pass
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
            reader.join(timeout=5)
            stream.close()
        diagnostic = b"".join(chunks).decode("utf-8", errors="replace")
        if process.returncode:
            # Tool output may contain source text and private paths. Do not log/display it.
            raise ConversionError(
                f"{args[0]} failed (exit {process.returncode}). "
                "Check the document is valid and within the configured limits."
            )
        self.check()
        return diagnostic + "\n" + "\n".join(sorted(notices))
