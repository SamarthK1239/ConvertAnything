import html
import json
import secrets
import shutil
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Generator
from contextlib import asynccontextmanager
from itertools import chain
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError
from starlette.background import BackgroundTask
from starlette.datastructures import FormData, UploadFile
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from convertanything import db
from convertanything.config import ConversionError, Settings
from convertanything.converters.base import Options
from convertanything.converters.registry import CONVERTERS
from convertanything.storage import stream_zip
from convertanything.worker import workspace

PACKAGE = Path(__file__).parent


class BodyLimit:
    def __init__(self, app: ASGIApp, limit: int):
        self.app, self.limit = app, limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        total = 0

        async def limited() -> Message:
            nonlocal total
            message = await receive()
            total += len(message.get("body", b""))
            if total > self.limit:
                raise HTTPException(413, "Request exceeds the configured batch size.")
            return message

        await self.app(scope, limited, send)


def csrf(request: Request, form: FormData) -> None:
    token = str(form.get("csrf", ""))
    cookie = request.cookies.get("csrf", "")
    origin = request.headers.get("origin")
    try:
        same_origin = not origin or urlsplit(origin).netloc == request.headers.get("host")
    except ValueError:
        same_origin = False
    if not cookie or not secrets.compare_digest(cookie.encode(), token.encode()) or not same_origin:
        raise HTTPException(403, "Form expired or cross-site request blocked. Reload the page.")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    templates = Jinja2Templates(directory=PACKAGE / "templates")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db.initialize(settings)
        # A single web process owns downloads. After restart none of its old streams survive.
        with db.connection(settings) as connection:
            connection.execute("DELETE FROM leases")
            connection.commit()
        yield

    app = FastAPI(title="ConvertAnything", lifespan=lifespan)
    app.state.settings = settings
    app.add_middleware(BodyLimit, limit=settings.max_batch_bytes + 1024**2)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts.split(","))
    app.mount("/static", StaticFiles(directory=PACKAGE / "static"), name="static")

    @app.middleware("http")
    async def security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self'; frame-src 'self'; frame-ancestors 'self'; "
            "base-uri 'none'; form-action 'self'; object-src 'none'"
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(ConversionError)
    async def conversion_error(request: Request, exc: ConversionError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(ValidationError)
    async def option_error(request: Request, exc: ValidationError) -> JSONResponse:
        return JSONResponse({"detail": "Options exceed the supported length or format."}, 400)

    @app.get("/", response_class=HTMLResponse)
    async def home(request: Request) -> Response:
        token = request.cookies.get("csrf") or secrets.token_urlsafe(32)
        response = templates.TemplateResponse(
            request,
            "index.html",
            {
                "converters": CONVERTERS.values(),
                "csrf": token,
                "settings": settings,
            },
        )
        response.set_cookie(
            "csrf", token, httponly=True, samesite="strict", secure=request.url.scheme == "https"
        )
        return response

    @app.get("/health")
    def health() -> dict[str, str]:
        with db.connection(settings) as connection:
            connection.execute("SELECT 1").fetchone()
        return {"status": "ok"}

    @app.get("/api/jobs")
    def jobs() -> list[dict[str, object]]:
        return [
            {
                **job.model_dump(exclude={"options"}),
                "warnings": json.loads(job.warnings),
                "format": CONVERTERS[job.converter].output,
                "expires": job.finished + settings.retention_seconds if job.finished else None,
            }
            for job in db.list_jobs(settings)
        ]

    @app.post("/api/batches")
    async def submit(request: Request) -> dict[str, str]:
        staged: list[Path] = []
        accepted = False
        try:
            async with request.form(max_files=settings.max_inputs, max_fields=20) as form:
                csrf(request, form)
                converter_id = str(form.get("converter", ""))
                if converter_id not in CONVERTERS:
                    raise ConversionError("Choose a supported conversion.")
                converter = CONVERTERS[converter_id]
                options = Options(
                    title=str(form.get("title", "")),
                    author=str(form.get("author", "")),
                    entry=str(form.get("entry", "")),
                )
                urls = [
                    line.strip() for line in str(form.get("urls", "")).splitlines() if line.strip()
                ]
                uploads = [
                    item
                    for item in form.getlist("files")
                    if isinstance(item, UploadFile) and item.filename
                ]
                if not 0 < len(uploads) + len(urls) <= settings.max_inputs:
                    raise ConversionError(f"Submit 1-{settings.max_inputs} files/URLs.")
                if urls and converter_id != "html-epub":
                    raise ConversionError("URLs are supported only for HTML-to-EPUB.")
                batch_id = str(uuid.uuid4())
                inputs: list[tuple[str, str, str, str]] = []
                total = 0
                for upload in uploads:
                    name = (upload.filename or "upload").replace("\\", "/").split("/")[-1][:200]
                    if Path(name).suffix.lower() not in converter.extensions:
                        raise ConversionError(f"Unsupported input extension: {name}")
                    job_id = str(uuid.uuid4())
                    root = workspace(settings, job_id)
                    root.mkdir()
                    staged.append(root)
                    size = 0
                    with (root / "source").open("wb") as target:
                        while chunk := await upload.read(65536):
                            size += len(chunk)
                            total += len(chunk)
                            if size > settings.max_file_bytes or total > settings.max_batch_bytes:
                                raise ConversionError(
                                    "Upload exceeds the file or batch byte limit."
                                )
                            if shutil.disk_usage(settings.data_dir).free < settings.max_job_bytes:
                                raise ConversionError("Insufficient free disk space.")
                            target.write(chunk)
                    if not size:
                        raise ConversionError("Empty files cannot be converted.")
                    inputs.append((job_id, converter_id, name, options.model_dump_json()))
                for url in urls:
                    url_options = options.model_copy(update={"url": url})
                    if len(url) > 2048:
                        raise ConversionError("URL is too long.")
                    try:
                        parts = urlsplit(url)
                    except ValueError as exc:
                        raise ConversionError("Enter a valid public HTTP/HTTPS URL.") from exc
                    if parts.scheme not in ("http", "https") or not parts.hostname:
                        raise ConversionError("Enter a valid public HTTP/HTTPS URL.")
                    job_id = str(uuid.uuid4())
                    root = workspace(settings, job_id)
                    root.mkdir()
                    staged.append(root)
                    (root / "source").touch()
                    inputs.append(
                        (
                            job_id,
                            converter_id,
                            f"Webpage: {parts.hostname}",
                            url_options.model_dump_json(),
                        )
                    )
                db.enqueue(settings, batch_id, inputs)
                accepted = True
                return {"batch_id": batch_id}
        except ValidationError as exc:
            raise ConversionError("Options exceed the supported length or format.") from exc
        finally:
            if not accepted:
                for root in staged:
                    shutil.rmtree(root)

    def required_job(job_id: str) -> db.Job:
        job = db.get_job(settings, job_id)
        if not job:
            raise HTTPException(404, "Job not found or expired.")
        return job

    @app.post("/api/jobs/{job_id}/cancel")
    async def cancel(job_id: str, request: Request) -> dict[str, str]:
        async with request.form() as form:
            csrf(request, form)
        required_job(job_id)
        db.cancel(settings, job_id)
        return {"status": "cancellation requested"}

    @app.post("/api/jobs/{job_id}/retry")
    async def retry(job_id: str, request: Request) -> dict[str, str]:
        async with request.form() as form:
            csrf(request, form)
            old = required_job(job_id)
            if old.state not in db.TERMINAL:
                raise ConversionError("Only completed jobs can be retried.")
            options = Options.model_validate_json(old.options)
            if str(form.get("entry", "")):
                options.entry = str(form["entry"])
        job_id, batch_id = str(uuid.uuid4()), str(uuid.uuid4())
        root = workspace(settings, job_id)
        root.mkdir()
        try:
            with db.lease(settings, [old.id]):
                shutil.copyfile(workspace(settings, old.id) / "source", root / "source")
            db.enqueue(
                settings, batch_id, [(job_id, old.converter, old.name, options.model_dump_json())]
            )
        except Exception:
            shutil.rmtree(root)
            raise
        return {"batch_id": batch_id}

    def file_stream(job: db.Job, name: str) -> Generator[bytes, None, None]:
        with db.lease(settings, [job.id]):
            with (workspace(settings, job.id) / name).open("rb") as source:
                while chunk := source.read(65536):
                    yield chunk

    def streaming(
        iterator: Generator[bytes, None, None],
        media_type: str,
        headers: dict[str, str] | None = None,
    ) -> StreamingResponse:
        # Acquire leases/open files before sending headers so expiry is a proper HTTP error.
        first = next(iterator, b"")
        return StreamingResponse(
            chain((first,), iterator),
            media_type=media_type,
            headers=headers,
            background=BackgroundTask(iterator.close),
        )

    @app.get("/api/jobs/{job_id}/download")
    def download(job_id: str) -> StreamingResponse:
        job = required_job(job_id)
        if job.state != "succeeded":
            raise ConversionError("The result is not ready.")
        extension = CONVERTERS[job.converter].output
        return streaming(
            file_stream(job, f"result.{extension}"),
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": f'attachment; filename="converted-{job.id}.{extension}"'
            },
        )

    @app.get("/api/batches/{batch_id}/download")
    def batch_download(batch_id: str) -> StreamingResponse:
        selected = [job for job in db.batch_jobs(settings, batch_id) if job.state == "succeeded"]
        if not selected:
            raise HTTPException(404, "No completed results are available.")

        def stream() -> Generator[bytes, None, None]:
            with db.lease(settings, [job.id for job in selected]):
                files = [
                    (
                        workspace(settings, job.id) / f"result.{CONVERTERS[job.converter].output}",
                        f"{job.id}.{CONVERTERS[job.converter].output}",
                    )
                    for job in selected
                ]
                yield from stream_zip(files)

        return streaming(
            stream(),
            media_type="application/zip",
            headers={
                "Content-Disposition": 'attachment; filename="converted-batch.zip"',
            },
        )

    @app.get("/api/jobs/{job_id}/preview", response_class=HTMLResponse)
    def preview(job_id: str) -> Response:
        job = required_job(job_id)
        if job.state != "succeeded":
            raise ConversionError("The preview is not ready.")
        root = workspace(settings, job.id)
        with db.lease(settings, [job.id]):
            if CONVERTERS[job.converter].output == "png":
                from PIL import Image

                with Image.open(root / "result.png") as image:
                    dimensions = f"{image.width} x {image.height}"
                original = (root / "source").stat().st_size
                size = (root / "result.png").stat().st_size
                content = (
                    f"<p>{dimensions}; source {original:,} bytes; result {size:,} bytes.</p>"
                    "<p>PNG preserves decoded JPEG pixels after orientation/color correction.</p>"
                    f'<h2>Before</h2><img src="/api/jobs/{job.id}/thumbnail" alt="Source preview">'
                    f'<h2>After</h2><img src="/api/jobs/{job.id}/thumbnail" alt="Result">'
                )
            else:
                content = (
                    "<h2>Contents</h2><pre>"
                    + html.escape((root / "toc.txt").read_text())
                    + "</pre><h2>Reading sample</h2><pre>"
                    + html.escape((root / "preview.txt").read_text())
                    + "</pre>"
                )
        return HTMLResponse(
            '<!doctype html><html><head><meta charset="utf-8"><title>Preview</title>'
            '<link rel="stylesheet" href="/static/style.css"></head><body>'
            + content
            + "</body></html>"
        )

    @app.get("/api/jobs/{job_id}/thumbnail")
    def thumbnail(job_id: str) -> StreamingResponse:
        job = required_job(job_id)
        if job.state != "succeeded" or CONVERTERS[job.converter].output != "png":
            raise HTTPException(404, "Image preview not available.")
        return streaming(file_stream(job, "preview.png"), media_type="image/png")

    return app


app = create_app()
