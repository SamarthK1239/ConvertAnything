# ConvertAnything

The goal of this project is to provide a single, unified platform to perform a almost any conversion that comes to mind.

Tech Specs:
- Runs locally in a docker container
- Serves a webpage that can be accessed over TailScale that allows users to use the tool easily
- Is extensible for new conversions as they are needed down the line
- Correctly organizes conversion types in a way that makes it easy to find (we're not going to be converting an image to audio, for example.)
- Ideally python based for the processing side of things unless there's a good reason to go another way.
- Provides a preview window where needed

This project will have access to decently powerful hardware, namely 2x Xeons, an Nvidia RTX 3090 and an Nvidia Tesla V100. Don't use all the resources, and definitely optimize, but don't hyper optimize either, especially if runs will be shorter using more hardware.

Starting conversions:
- HTML to EPUB
- PDF to EPUB
- JPG to PNG

Categories to keep in mind:
- Text
- Image
- Audio
- Video (potentially)

## Implementation

The initial Python-first application implements the starting conversions above,
including English OCR and public static webpage inputs. It uses FastAPI/Jinja,
a small locally served JavaScript UI, SQLite, and a separate worker. No frontend
build pipeline, Redis, cloud conversion service, GPU runtime, or app accounts are
needed. Docker Compose runs two services from one image.

### Quick start

Requires Docker Engine with the Compose plugin:

```sh
cp .env.example .env
docker compose up --build -d
docker compose ps
curl --fail http://127.0.0.1:18873/health
```

Open <http://127.0.0.1:18873>. `CONVERT_PORT=18873` in `.env` selects the host
port; change it if that port is occupied. The container continues to listen on
port 8000. Image building downloads dependencies; uploaded documents are
processed locally. Only public webpage acquisition needs outbound network access
at runtime.

To stop the app while preserving jobs/results:

```sh
docker compose down
```

The named `convertanything_data` volume contains the SQLite database and job
workspaces. Do not mount it over NFS or run multiple web/worker instances.

### Tailscale access

Keep Tailscale on the host. First add your node's exact HTTPS hostname to
`CONVERT_ALLOWED_HOSTS` in `.env`, alongside `localhost,127.0.0.1`, and recreate
the services. Then configure **Serve**, not Funnel:

```sh
docker compose up -d
tailscale serve --bg http://127.0.0.1:18873
tailscale serve status
```

Use the printed HTTPS URL from a device on your tailnet. Tailnet ACLs/grants
control who can reach the app. No public host port is published: Docker binds
only `127.0.0.1`. Do not enable Funnel, add wildcard allowed hosts, or expose the
app directly to the internet. This is a shared trusted-user service: everyone
with access can view/download all queued inputs' results and retry/cancel jobs.

### Supported inputs and limitations

| Conversion | Behavior |
| --- | --- |
| JPG/JPEG → PNG | Validates decoded JPEGs, applies EXIF orientation, handles grayscale/CMYK, preserves applicable ICC color profiles, strips EXIF including location metadata, and does not resize the result. PNG cannot restore details already lost to JPEG compression. |
| HTML/ZIP → EPUB 3 | Preserves supported text structure, links, tables, and raster images. Local HTML links are included in traversal order. Scripts, original CSS, embedded active content, and unsupported images are removed with warnings. |
| Public URL → EPUB 3 | Fetches one static HTML page and up to 50 supported images. No crawling, browser JavaScript, cookies, logins, paywall bypass, or remote stylesheets. Non-public addresses and unsafe redirects are blocked. |
| PDF → EPUB 3 | **Text-first** reflow using English OCRmyPDF/Tesseract, Poppler text extraction, then Calibre. PDF illustrations, tables, and page layout are not retained. Reading order, formulas, columns, and poor scans may be imperfect. Password-protected PDFs are rejected. |

A direct OCR-PDF-to-Calibre pipeline was tested and rejected because it generated
an image-only EPUB for a scan. The implemented text-first pipeline passed clean
English scan, native-text, and mixed-page fixtures, including EPUBCheck.
Pages already containing text are not OCRed again; text inside an image on such
a page can therefore be missing. OCR warnings are shown with the result.

For HTML bundles, upload a ZIP containing HTML and its images. If more than one
HTML file exists, set the **ZIP entry document**, such as `book/index.html`.
Candidates are reported if selection is needed; set the entry override on retry.
Standalone HTML cannot read adjacent host files or fetch remote images. Styling
is intentionally normalized rather than attempting to preserve arbitrary CSS.

Image previews show bounded before/after thumbnails. EPUB previews contain a
bounded plain-text reading sample and headings extracted from the actual output,
not an exact simulation of a particular e-reader. Previews never render raw
uploaded HTML. Download results individually or as a streamed batch ZIP.

### Jobs, limits, and retention

- Up to 20 files/URLs per batch, 100 MiB per file, 500 MiB aggregate uploaded
  content, 500 PDF pages, and 40 million decoded pixels per image.
- One conversion at a time; two OCR processes, with native thread counts bounded.
- Web: 1 CPU/1 GiB RAM. Worker: 4 CPUs/8 GiB RAM and bounded process count.
- Each job has a 30-minute deadline and a 512 MiB working-file budget. Large or
  difficult scans may hit these limits even below the upload/page limits.
- ZIPs: 1,000 entries and 200 MiB expanded content; no traversal, symlinks,
  encrypted files, or nested archives.
- URLs: standard HTTP/HTTPS ports, five redirects, 10 MiB HTML, 50 MiB total
  acquired content, 30 seconds/request, and a 120-second acquisition budget.
  Compressed HTTP responses are rejected; the client requests identity encoding.
- A 10 GiB managed storage budget reserves up to the per-job working budget for
  queued jobs. Admission can reject a batch before the input-count limit when
  capacity is reserved. The queue holds at most 100 jobs subject to storage.
- Terminal jobs and all their files/details expire after 24 hours. Active
  downloads temporarily lease results. Queued/running work is not expired.
  Incomplete upload staging is reclaimed after one hour.
- The queue view shows the latest 200 jobs. Batch ZIPs include all available
  successes in that batch, independently of this display limit.
- Jobs survive page refreshes and web restarts. An interrupted worker marks its
  running job failed on startup; retries are explicit and create a new job.

Limits are enforced by validation, periodic checks, and Docker cgroups. Filesystem
checks are not a hard quota: native tools can temporarily overshoot between
checks, and multipart spooling uses the web container's bounded `/tmp`. Use a
dedicated filesystem/volume quota when a hard host disk ceiling is required.
Containers are defense in depth, not a complete hostile-document sandbox.

The common runtime overrides are in `.env.example`. For other `Settings` fields
in [config.py](src/convertanything/config.py), add the uppercase `CONVERT_` name
to the shared `environment` section of [compose.yaml](compose.yaml). Do not
change retention while a download is in progress. Rebuild images for converter
security updates; pinned OS package versions may need updating if superseded
in the upstream package repository.

### Troubleshooting and maintenance

```sh
docker compose ps
docker compose logs --tail=100 web worker
docker compose exec worker ebook-convert --version
docker compose exec worker ocrmypdf --version
```

Only job IDs and error classes are logged by the worker, not tool output or
document text. User-facing failures distinguish invalid inputs, timeouts,
storage limits, missing tools, and interrupted work. A generic unexpected-error
message means a converter needs investigation, not that an empty result worked.
After a cancelled/failed job, use Retry; supply a ZIP entry override if needed.
If tailnet requests return “Invalid host header”, add the exact Serve hostname
to `CONVERT_ALLOWED_HOSTS`.

For a consistent backup, stop both services before backing up the **entire**
named volume (database, WAL files if present, and jobs), using your Docker volume
backup tooling. Restore into an empty named volume owned by UID/GID 10001, then
start the services. A restart does not reset expiry timestamps. Avoid backing up
documents longer than your intended retention policy.

### Development and tests

```sh
uv sync --frozen
uv run ruff check .
uv run ruff format --check .
uv run mypy src
uv run pytest -m "not integration"
docker build --target test -t convertanything:test .
docker run --rm --cpus=4 --memory=8g convertanything:test
docker run --rm --cpus=4 --memory=8g convertanything:test python /tests/quality_probe.py
```

The container includes Calibre, OCRmyPDF/Tesseract English, Poppler, and
EPUBCheck; host-only tests skip real binary integration. Each generated EPUB
is checked before publication. Test documents are synthetic and contain no
private material. The Docker image preserves installed tools' license notices
under `/usr/share/doc`; dependency licenses continue to apply.

For a UI smoke test against a running local deployment:

```sh
uv run playwright install chromium
uv run python tests/browser_smoke.py http://127.0.0.1:18873
```

To run outside Docker, install the same conversion binaries, set an absolute
`CONVERT_DATA_DIR`, and start `uv run uvicorn convertanything.app:app` and
`uv run convertanything-worker` in separate terminals. Container deployment is
the supported environment for the pinned binary pipeline.

### Adding a conversion

1. Implement a typed runner accepting `(source, output, options, context)` in
   [converters/](src/convertanything/converters/). Write only inside its workspace.
2. Register a `Converter` with category, input extensions, output extension, and
   runner in [registry.py](src/convertanything/converters/registry.py).
3. Use `context.stage`, `context.check`, and `context.run` for bounded processing.
   Raise `ConversionError` for actionable failures. Add output validation and
   any required preview support.
4. Add focused valid/invalid-input and real-tool tests, add dependencies to the
   image if necessary, and update the supported-input table.

The registry drives conversion choices, but format-specific options/previews
still need deliberate UI support. Audio/video are future categories, not
advertised placeholder features.