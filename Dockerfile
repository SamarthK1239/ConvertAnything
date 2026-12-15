FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    QT_QPA_PLATFORM=offscreen OMP_THREAD_LIMIT=1 OPENBLAS_NUM_THREADS=1 \
    HOME=/tmp/home XDG_CACHE_HOME=/tmp/cache \
    CONVERT_DATA_DIR=/data

RUN apt-get update && apt-get install -y --no-install-recommends \
    calibre=6.13.0+repack-2+deb12u10 ocrmypdf=14.0.1+dfsg1-1 \
    tesseract-ocr-eng=1:4.1.0-2 poppler-utils=22.12.0-2+deb12u3 epubcheck=4.2.6-2 \
    fonts-dejavu-core=2.37-6 tini=0.19.0-1+b3 curl=7.88.1-10+deb12u15 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY --from=ghcr.io/astral-sh/uv:0.11.16 /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev && useradd --uid 10001 --create-home app \
    && mkdir /data && chown app:app /data
ENV PATH="/app/.venv/bin:$PATH"
USER app
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["uvicorn", "convertanything.app:app", "--host", "0.0.0.0", "--port", "8000"]

FROM runtime AS test
USER root
RUN uv sync --frozen --group dev
COPY tests /tests
USER app
CMD ["python", "-m", "pytest", "/tests", "-c", "/app/pyproject.toml", "-o", "cache_dir=/tmp/pytest-cache", "-q"]

FROM runtime AS production
