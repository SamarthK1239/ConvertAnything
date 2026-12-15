"""Synthetic, redistributable fixtures for the real converter quality gate."""

import difflib
import html
import re
import subprocess
import tempfile
import zipfile
from pathlib import Path

from bs4 import BeautifulSoup
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader, PdfWriter

TEXT = (
    "The quiet garden holds a thousand stories.\n"
    "Every morning the sunlight crosses the old stone wall.\n"
    "English words should remain readable after conversion."
)


def epub_text(path: Path) -> str:
    with zipfile.ZipFile(path) as archive:
        return " ".join(
            BeautifulSoup(archive.read(name), "html.parser").get_text(" ", strip=True)
            for name in archive.namelist()
            if name.endswith((".html", ".xhtml"))
        )


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def run(*args: str) -> None:
    result = subprocess.run(args, timeout=180, capture_output=True, text=True)
    if result.returncode:
        print(result.stdout, result.stderr)
    result.check_returncode()


def main() -> None:
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        image = Image.new("RGB", (1700, 2200), "white")
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 32)
        draw = ImageDraw.Draw(image)
        draw.multiline_text((100, 150), TEXT, font=font, fill="black", spacing=20)
        scan = root / "scan.pdf"
        image.save(scan, resolution=200)
        native = root / "native.pdf"
        run("ebook-convert", str(_html(root)), str(native))
        writer = PdfWriter()
        writer.append(PdfReader(native))
        writer.append(PdfReader(scan))
        mixed = root / "mixed.pdf"
        writer.write(mixed)
        for source in (scan, native, mixed):
            prepared = root / f"{source.stem}-ocr.pdf"
            run(
                "ocrmypdf",
                "--skip-text",
                "--output-type",
                "pdf",
                "--optimize",
                "0",
                "--jobs",
                "2",
                "-l",
                "eng",
                str(source),
                str(prepared),
            )
            target = root / f"{source.stem}.epub"
            extracted = root / f"{source.stem}.txt"
            run("pdftotext", "-enc", "UTF-8", str(prepared), str(extracted))
            document = root / f"{source.stem}.html"
            document.write_text(
                "<html><head><title>Fixture</title></head><body>"
                + "".join(
                    f"<p>{html.escape(paragraph)}</p>"
                    for paragraph in extracted.read_text().split("\n\n")
                    if paragraph.strip()
                )
                + "</body></html>"
            )
            run("ebook-convert", str(document), str(target), "--epub-version", "3")
            text = normalize(epub_text(target))
            expected = normalize(TEXT)
            if source == scan:
                # Extra cover/TOC text is irrelevant; compare the recovered passage itself.
                start = text.find("the quiet")
                passage = text[start : start + len(expected)]
                error = 1 - difflib.SequenceMatcher(None, expected, passage).ratio()
                assert start >= 0 and error <= 0.05, (error, text)
                print(f"Scanned PDF normalized character mismatch: {error:.2%}")
            if source in (native, mixed):
                assert "native sentinel paragraph" in text, text
            if source in (scan, mixed):
                assert "thousand stories" in text, text
            run("java", "-jar", "/usr/share/java/epubcheck.jar", str(target))
            print(f"{source.stem}: searchable EPUB and EPUBCheck passed")
        target = root / "html.epub"
        run("ebook-convert", str(root / "source.html"), str(target), "--epub-version", "3")
        run("java", "-jar", "/usr/share/java/epubcheck.jar", str(target))
        with zipfile.ZipFile(target) as archive:
            assert any(n.endswith(".png") for n in archive.namelist())
        assert "native sentinel paragraph" in normalize(epub_text(target))
        print("HTML: text, image, and EPUBCheck passed")


def _html(root: Path) -> Path:
    Image.new("RGB", (30, 30), "green").save(root / "image.png")
    source = root / "source.html"
    source.write_text(
        "<html><head><title>Fixture</title></head><body><h1>Chapter One</h1>"
        '<p>Native sentinel paragraph.</p><img src="image.png" alt="Green square"/>'
        "</body></html>"
    )
    return source


if __name__ == "__main__":
    main()
