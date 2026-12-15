import io
import shutil
import socket
import stat
import zipfile

import pytest
from conftest import new_job
from PIL import Image

from convertanything import db
from convertanything.config import ConversionError
from convertanything.converters import html
from convertanything.converters.base import Options
from convertanything.fetch import destination
from convertanything.worker import execute


def bundle(entries):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, content in entries:
            archive.writestr(name, content)
    return output.getvalue()


@pytest.mark.parametrize("name", ["../escape", "/absolute", "C:/file", "dir\\file", "nested.zip"])
def test_unsafe_archives(settings, name):
    job, ctx = new_job(settings, "html-epub", bundle([(name, "bad")]))
    with pytest.raises(ConversionError, match="unsafe"):
        html.extract(ctx.root / "source", ctx.root / "bundle", ctx)


def test_archive_symlinks_and_expansion(settings):
    entry = zipfile.ZipInfo("link")
    entry.external_attr = (stat.S_IFLNK | 0o777) << 16
    _, ctx = new_job(settings, "html-epub", bundle([(entry, "/etc/passwd")]))
    with pytest.raises(ConversionError, match="unsafe"):
        html.extract(ctx.root / "source", ctx.root / "bundle", ctx)
    settings.max_expanded_bytes = 1
    _, ctx = new_job(settings, "html-epub", bundle([("index.html", "oversize")]))
    with pytest.raises(ConversionError, match="expanded"):
        html.extract(ctx.root / "source", ctx.root / "bundle", ctx)


def test_html_sanitization_and_entry_selection(settings):
    data = bundle(
        [
            (
                "one.html",
                '<h1>Heading</h1><p onclick="evil()">Text<script>evil()</script></p>'
                '<style>@import "http://localhost";</style><img src="file:///etc/passwd">'
                '<a href="two.html">Chapter two</a>',
            ),
            ("two.html", "<p>Second paragraph</p>"),
        ]
    )
    _, ctx = new_job(settings, "html-epub", data)
    with pytest.raises(ConversionError, match="Candidates"):
        html.prepare(ctx.root / "source", Options(), ctx)
    _, ctx = new_job(settings, "html-epub", data)
    result = html.prepare(ctx.root / "source", Options(entry="one.html"), ctx).read_text()
    assert "Heading" in result and "Second paragraph" in result
    for unsafe in ("script", "onclick", "file:", "@import"):
        assert unsafe not in result
    assert ctx.warnings


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.1",
        "169.254.169.254",
        "100.100.100.100",
        "::1",
        "::ffff:127.0.0.1",
        "fc00::1",
        "fe80::1",
        "224.0.0.1",
    ],
)
def test_ssrf_addresses(monkeypatch, address):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 80))],
    )
    with pytest.raises(ConversionError, match="public"):
        destination("http://example.test")


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "http://user:pass@example.com",
        "http://example.com:8080",
        "http://example.com\\@localhost",
        "http://example.com/\nheader",
    ],
)
def test_ssrf_schemes(url):
    with pytest.raises(ConversionError):
        destination(url)


def test_public_dns_is_pinned_and_mixed_dns_rejected(monkeypatch):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", 443))],
    )
    assert destination("https://example.test") == ("example.test", 443, "93.184.215.14", True)
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", 443)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443)),
        ],
    )
    with pytest.raises(ConversionError):
        destination("https://example.test")


@pytest.mark.integration
def test_real_html_epub(settings):
    if not shutil.which("ebook-convert"):
        pytest.skip("Run inside the test container for real converter validation")
    image = io.BytesIO()
    Image.new("RGB", (20, 20), "green").save(image, "PNG")
    data = bundle(
        [
            (
                "index.html",
                "<h1>A chapter</h1><p>Searchable café sentinel.</p>"
                '<p><img src="image.png" alt="Green square"></p>',
            ),
            ("image.png", image.getvalue()),
        ]
    )
    job, ctx = new_job(settings, "html-epub", data, Options(title="A fixture"))
    execute(settings, job)
    saved = db.get_job(settings, job.id)
    assert saved.state == "succeeded", saved.error
    assert "café sentinel" in (ctx.root / "preview.txt").read_text()
    with zipfile.ZipFile(ctx.root / "result.epub") as archive:
        assert any(name.endswith(".png") for name in archive.namelist())


@pytest.mark.integration
def test_real_pdf_pipeline(settings):
    if not shutil.which("ebook-convert"):
        pytest.skip("Run inside the test container for PDF/OCR validation")
    from PIL import ImageDraw, ImageFont

    image = Image.new("RGB", (1700, 2200), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 32)
    draw.text((100, 150), "The quiet garden holds a thousand stories.", font=font, fill="black")
    source = io.BytesIO()
    image.save(source, "PDF", resolution=200)
    job, ctx = new_job(settings, "pdf-epub", source.getvalue())
    execute(settings, job)
    saved = db.get_job(settings, job.id)
    assert saved.state == "succeeded", saved.error
    assert "thousand stories" in (ctx.root / "preview.txt").read_text()
    assert "text-first" in saved.warnings
