"""Verify durable jobs against this project's local Compose deployment."""

import io
import os
import subprocess
import sys
import time

import httpx
from PIL import Image


def compose(*args: str) -> None:
    subprocess.run(["docker", "compose", *args], check=True, timeout=90)


def main() -> None:
    port = os.environ.get("CONVERT_PORT", "8000")
    image = io.BytesIO()
    Image.new("RGB", (30, 20), "blue").save(image, "JPEG")
    with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=15) as client:
        client.get("/").raise_for_status()
        token = client.cookies["csrf"]
        compose("stop", "worker")
        try:
            response = client.post(
                "/api/batches",
                data={"csrf": token, "converter": "jpeg-png"},
                files={"files": ("restart-fixture.jpg", image.getvalue(), "image/jpeg")},
            )
            response.raise_for_status()
            batch_id = response.json()["batch_id"]
            compose("restart", "web")
            for _ in range(30):
                try:
                    if client.get("/health").status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                time.sleep(1)
            queued = [job for job in client.get("/api/jobs").json() if job["batch_id"] == batch_id]
            assert len(queued) == 1 and queued[0]["state"] == "queued", queued
        finally:
            compose("start", "worker")
        for _ in range(30):
            job = next(
                item for item in client.get("/api/jobs").json() if item["batch_id"] == batch_id
            )
            if job["state"] in ("succeeded", "failed", "cancelled"):
                break
            time.sleep(1)
        assert job["state"] == "succeeded", job
        assert client.get(f"/api/jobs/{job['id']}/download").content.startswith(b"\x89PNG")
        if "--public-url" in sys.argv:
            response = client.post(
                "/api/batches",
                data={
                    "csrf": token,
                    "converter": "html-epub",
                    "urls": "https://example.com",
                },
            )
            response.raise_for_status()
            url_batch = response.json()["batch_id"]
            for _ in range(150):
                url_job = next(
                    item for item in client.get("/api/jobs").json() if item["batch_id"] == url_batch
                )
                if url_job["state"] in ("succeeded", "failed", "cancelled"):
                    break
                time.sleep(1)
            assert url_job["state"] == "succeeded", url_job
            print("Public HTTPS URL-to-EPUB passed.")
    print("Queued job and download survived web restart and worker stop/start.")


if __name__ == "__main__":
    main()
