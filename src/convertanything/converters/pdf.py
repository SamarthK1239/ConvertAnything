import html
from pathlib import Path

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from convertanything.config import ConversionError
from convertanything.converters.base import Options
from convertanything.converters.html import ebook
from convertanything.processes import Context


def convert(source: Path, output: Path, options: Options, ctx: Context) -> None:
    ctx.stage("Checking PDF")
    try:
        reader = PdfReader(source)
        if reader.is_encrypted:
            raise ConversionError("Password-protected PDFs are not supported. Decrypt it first.")
        if not 0 < len(reader.pages) <= ctx.settings.max_pdf_pages:
            raise ConversionError("PDF is empty or exceeds the configured page limit.")
    except (PdfReadError, ValueError) as exc:
        raise ConversionError("PDF could not be read.") from exc
    searchable = ctx.root / "searchable.pdf"
    ctx.stage("Recognizing English text")
    diagnostic = ctx.run(
        [
            "ocrmypdf",
            "--skip-text",
            "--output-type",
            "pdf",
            "--optimize",
            "0",
            "--jobs",
            str(ctx.settings.ocr_processes),
            "-l",
            "eng",
            "--tesseract-timeout",
            "120",
            str(source),
            str(searchable),
        ]
    )
    if any(
        term in diagnostic.lower()
        for term in (
            "tesseract took too long",
            "timed out",
            "timeout on",
            "too big",
            "skipping page",
        )
    ):
        ctx.warnings.append(
            "OCR reported skipped or slow content. "
            "Some pages may be incomplete; review the preview."
        )
    ctx.stage("Extracting reading text")
    extracted = ctx.root / "text.txt"
    ctx.run(["pdftotext", "-enc", "UTF-8", str(searchable), str(extracted)])
    text = extracted.read_text(encoding="utf-8")
    if not text.strip():
        raise ConversionError("PDF has no readable text after OCR.")
    prepared = ctx.root / "document.html"
    paragraphs = "".join(
        f"<p>{html.escape(' '.join(paragraph.split()))}</p>"
        for paragraph in text.split("\n\n")
        if paragraph.strip()
    )
    prepared.write_text(
        '<html><head><meta charset="utf-8"><title>Converted PDF</title></head>'
        f"<body>{paragraphs}</body></html>",
        encoding="utf-8",
    )
    ctx.warnings.append(
        "PDF conversion is text-first: illustrations, tables, and page layout are not retained. "
        "English OCR may be inaccurate; images on pages already containing text are not OCRed."
    )
    ebook(prepared, output, options, ctx)
