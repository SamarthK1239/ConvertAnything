import io
import sys
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from conftest import new_job
from fastapi.testclient import TestClient
from PIL import Image, ImageOps

from convertanything import db
from convertanything.app import create_app
from convertanything.config import Cancelled, ConversionError
from convertanything.storage import stream_zip
from convertanything.worker import cleanup, execute


def jpeg(mode="RGB", orientation=None):
    image = Image.new(mode, (30, 20), 80)
    exif = Image.Exif()
    if orientation:
        exif[274] = orientation
    output = io.BytesIO()
    image.save(output, "JPEG", exif=exif)
    return output.getvalue()


@pytest.mark.parametrize(
    "mode,orientation", [("RGB", None), ("L", None), ("CMYK", None), ("RGB", 6)]
)
def test_image_conversion(settings, mode, orientation):
    data = jpeg(mode, orientation)
    job, ctx = new_job(settings, content=data)
    execute(settings, job)
    saved = db.get_job(settings, job.id)
    assert saved.state == "succeeded", saved.error
    with Image.open(ctx.root / "result.png") as output, Image.open(io.BytesIO(data)) as original:
        expected = ImageOps.exif_transpose(original)
        if mode == "CMYK":
            expected = expected.convert("RGB")
        assert output.size == expected.size
        assert output.tobytes() == expected.tobytes()
        assert not output.getexif()


def test_corrupt_and_pixel_limit(settings):
    job, ctx = new_job(settings, content=b"not an image")
    execute(settings, job)
    assert db.get_job(settings, job.id).state == "failed"
    assert not (ctx.root / "result.png").exists()
    settings.max_pixels = 20
    job, _ = new_job(settings, content=jpeg())
    execute(settings, job)
    assert "pixel limit" in db.get_job(settings, job.id).error


def test_atomic_claim(settings):
    job, _ = new_job(settings)
    with db.connection(settings) as connection:
        connection.execute("UPDATE jobs SET state='queued' WHERE id=?", (job.id,))
        connection.commit()
    with ThreadPoolExecutor(max_workers=4) as executor:
        claimed = list(executor.map(lambda _: db.claim(settings), range(4)))
    assert sum(item is not None for item in claimed) == 1


def test_timeout_and_cancellation(settings):
    job, ctx = new_job(settings)
    settings.job_seconds = 1
    start = time.monotonic()
    with pytest.raises(ConversionError, match="time limit"):
        ctx.run([sys.executable, "-c", "import time; time.sleep(20)"])
    assert time.monotonic() - start < 8
    db.cancel(settings, job.id)
    with pytest.raises(Cancelled):
        ctx.check()


def test_cleanup_respects_download(settings):
    job, ctx = new_job(settings, content=jpeg())
    execute(settings, job)
    with db.lease(settings, [job.id]):
        with db.connection(settings) as connection:
            connection.execute("UPDATE jobs SET finished=1 WHERE id=?", (job.id,))
            connection.execute("UPDATE leases SET created=1 WHERE job_id=?", (job.id,))
            connection.commit()
        cleanup(settings)
        assert ctx.root.exists()
    cleanup(settings)
    assert not ctx.root.exists()
    assert db.get_job(settings, job.id) is None


def test_streaming_zip_is_valid(tmp_path):
    files = []
    for index in range(3):
        path = tmp_path / str(index)
        path.write_bytes(bytes([index]) * 150_000)
        files.append((path, f"{index}.bin"))
    chunks = list(stream_zip(files))
    assert max(map(len, chunks)) < 70_000
    with zipfile.ZipFile(io.BytesIO(b"".join(chunks))) as archive:
        assert archive.read("2.bin") == bytes([2]) * 150_000


def test_api_batch_preview_download_retry(settings):
    with TestClient(create_app(settings)) as client:
        assert client.get("/").status_code == 200
        csrf = client.cookies["csrf"]
        response = client.post(
            "/api/batches",
            data={"csrf": csrf, "converter": "jpeg-png"},
            files=[
                ("files", ("test.jpg", jpeg(), "image/jpeg")),
                ("files", ("bad.jpg", b"invalid", "image/jpeg")),
            ],
        )
        assert response.status_code == 200, response.text
        batch_id = response.json()["batch_id"]
        while job := db.claim(settings):
            execute(settings, job)
        jobs = client.get("/api/jobs").json()
        assert {job["state"] for job in jobs} == {"succeeded", "failed"}
        good = next(job for job in jobs if job["state"] == "succeeded")
        assert "options" not in good
        assert client.get(f"/api/jobs/{good['id']}/preview").status_code == 200
        assert client.get(f"/api/jobs/{good['id']}/download").content.startswith(b"\x89PNG")
        result = client.get(f"/api/batches/{batch_id}/download")
        with zipfile.ZipFile(io.BytesIO(result.content)) as archive:
            assert len(archive.namelist()) == 1
        assert client.post(f"/api/jobs/{good['id']}/retry", data={"csrf": csrf}).status_code == 200
        retried = db.claim(settings)
        db.cancel(settings, retried.id)
        assert db.get_job(settings, good["id"]).state == "succeeded"


def test_api_rejects_bad_requests_and_rolls_back(settings):
    with TestClient(create_app(settings)) as client:
        client.get("/")
        token = client.cookies["csrf"]
        payload = {"csrf": token, "converter": "jpeg-png"}
        assert client.post("/api/batches", data={"converter": "jpeg-png"}).status_code == 403
        assert client.post("/api/batches", data={"csrf": "🌍"}).status_code == 403
        assert (
            client.post(
                "/api/batches", data=payload, headers={"Origin": "https://evil.example"}
            ).status_code
            == 403
        )
        settings.max_file_bytes = 10
        response = client.post("/api/batches", data=payload, files={"files": ("large.jpg", jpeg())})
        assert response.status_code == 400
        assert not list((settings.data_dir / "jobs").iterdir())
        assert not db.list_jobs(settings)


def test_expired_download_is_http_error(settings):
    job, _ = new_job(settings, content=jpeg())
    execute(settings, job)
    with db.connection(settings) as connection:
        connection.execute("UPDATE jobs SET finished=1 WHERE id=?", (job.id,))
        connection.commit()
    with TestClient(create_app(settings)) as client:
        assert client.get(f"/api/jobs/{job.id}/download").status_code == 400


def test_queue_reservations(settings):
    settings.storage_bytes = 1
    with pytest.raises(ConversionError, match="Storage budget"):
        new_job(settings)


def test_cancel_before_claim(settings):
    job, _ = new_job(settings)
    with db.connection(settings) as connection:
        connection.execute("UPDATE jobs SET state='queued' WHERE id=?", (job.id,))
        connection.commit()
    db.cancel(settings, job.id)
    assert db.claim(settings) is None
    assert db.get_job(settings, job.id).state == "cancelled"


def test_chunked_request_body_limit(settings):
    settings.max_batch_bytes = 1
    with TestClient(create_app(settings)) as client:
        response = client.post(
            "/api/batches",
            content=iter([b"x" * 600_000, b"x" * 600_000]),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        assert response.status_code == 413


def test_running_cancellation_stops_descendants(settings):
    job, ctx = new_job(settings)
    script = (
        "import pathlib,subprocess,sys,time;"
        "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)']);"
        "pathlib.Path('child.pid').write_text(str(p.pid));time.sleep(30)"
    )
    timer = threading.Timer(0.75, lambda: db.cancel(settings, job.id))
    timer.start()
    try:
        with pytest.raises(Cancelled):
            ctx.run([sys.executable, "-c", script])
    finally:
        timer.join()
    child = int((ctx.root / "child.pid").read_text())
    # A terminated orphan can briefly remain as a zombie until PID 1 reaps it.
    state = Path(f"/proc/{child}/stat")
    for _ in range(20):
        if not state.exists() or state.read_text().split()[2] == "Z":
            break
        time.sleep(0.1)
    else:
        pytest.fail(f"Converter descendant {child} is still running")
