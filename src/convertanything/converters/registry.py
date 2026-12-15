from convertanything.converters import html, image, pdf
from convertanything.converters.base import Converter

CONVERTERS = {
    converter.id: converter
    for converter in (
        Converter(
            "html-epub",
            "HTML / Webpage → EPUB",
            "Text / Documents",
            (".html", ".htm", ".zip"),
            "epub",
            html.convert,
        ),
        Converter(
            "pdf-epub",
            "PDF → EPUB (English OCR)",
            "Text / Documents",
            (".pdf",),
            "epub",
            pdf.convert,
        ),
        Converter(
            "jpeg-png", "JPG / JPEG → PNG", "Images", (".jpg", ".jpeg"), "png", image.convert
        ),
    )
}
