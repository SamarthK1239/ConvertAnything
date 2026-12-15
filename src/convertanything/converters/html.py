import html
import posixpath
import stat
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urljoin, urlsplit
from xml.etree import ElementTree

import nh3
from bs4 import BeautifulSoup

from convertanything.config import ConversionError
from convertanything.converters.base import Options
from convertanything.converters.image import load_image
from convertanything.fetch import Fetcher
from convertanything.processes import Context

TAGS = {
    "p",
    "div",
    "span",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "blockquote",
    "pre",
    "code",
    "ul",
    "ol",
    "li",
    "strong",
    "em",
    "b",
    "i",
    "u",
    "s",
    "sub",
    "sup",
    "br",
    "hr",
    "a",
    "img",
    "table",
    "thead",
    "tbody",
    "tr",
    "th",
    "td",
    "caption",
}


def local_path(root: Path, parent: Path, reference: str) -> Path:
    parts = urlsplit(reference)
    if parts.scheme or parts.netloc or "\\" in reference:
        raise ConversionError("HTML contains an unsupported asset reference.")
    resolved = (parent / unquote(parts.path)).resolve()
    if not resolved.is_relative_to(root.resolve()) or not resolved.is_file():
        raise ConversionError("HTML references a missing asset or a path outside its bundle.")
    return resolved


def extract(source: Path, target: Path, ctx: Context) -> None:
    target.mkdir()
    total = 0
    try:
        with zipfile.ZipFile(source) as archive:
            members = archive.infolist()
            if len(members) > ctx.settings.max_archive_members:
                raise ConversionError("ZIP contains too many entries.")
            seen: set[str] = set()
            for member in members:
                name = member.filename
                path = PurePosixPath(name)
                total += member.file_size
                if (
                    not name
                    or path.is_absolute()
                    or ".." in path.parts
                    or "\\" in name
                    or ":" in name
                    or name in seen
                    or member.flag_bits & 1
                    or stat.S_ISLNK(member.external_attr >> 16)
                    or path.suffix.lower() in (".zip", ".epub", ".7z", ".tar", ".gz")
                ):
                    raise ConversionError("ZIP contains unsafe, duplicate, or nested entries.")
                if total > ctx.settings.max_expanded_bytes:
                    raise ConversionError("ZIP exceeds its expanded-size limit.")
                seen.add(name)
                destination = target / path
                if member.is_dir():
                    destination.mkdir(parents=True, exist_ok=True)
                    continue
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as reader, destination.open("wb") as writer:
                    written = 0
                    while chunk := reader.read(65536):
                        written += len(chunk)
                        if written > member.file_size:
                            raise ConversionError("ZIP member exceeds its declared size.")
                        writer.write(chunk)
                        ctx.check()
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
        raise ConversionError("ZIP is corrupt or uses unsupported compression/encryption.") from exc


def prepare(source: Path, options: Options, ctx: Context) -> Path:
    prepared = ctx.root / "prepared"
    prepared.mkdir()
    fetcher = Fetcher(ctx) if options.url else None
    base_url = ""
    if fetcher:
        payload, content_type, base_url = fetcher.get(options.url, 10 * 1024**2)
        if content_type not in ("text/html", "application/xhtml+xml"):
            raise ConversionError("URL did not return an HTML page.")
        raw_root = ctx.root / "download"
        raw_root.mkdir()
        source = raw_root / "index.html"
        source.write_bytes(payload)
    elif zipfile.is_zipfile(source):
        raw_root = ctx.root / "bundle"
        extract(source, raw_root, ctx)
        documents = sorted(
            p for p in raw_root.rglob("*") if p.suffix.lower() in (".html", ".htm") and p.is_file()
        )
        if options.entry:
            source = local_path(raw_root, raw_root, options.entry)
            if source not in documents:
                raise ConversionError("Selected ZIP entry is not an HTML document.")
        elif len(documents) == 1:
            source = documents[0]
        else:
            choices = ", ".join(str(p.relative_to(raw_root)) for p in documents[:20])
            raise ConversionError(
                "Choose a ZIP entry document in the form and retry. "
                f"Candidates: {choices or 'none'}"
            )
    else:
        # Only the uploaded file and no neighboring files are accessible to standalone HTML.
        raw_root = ctx.root / "standalone"
        raw_root.mkdir()
        copied = raw_root / "index.html"
        copied.write_bytes(source.read_bytes())
        source = copied
    queue = [source]
    visited: set[Path] = set()
    fragments: list[str] = []
    image_count = 0
    while queue:
        ctx.check()
        document = queue.pop(0)
        if document in visited:
            continue
        visited.add(document)
        soup = BeautifulSoup(document.read_bytes(), "html.parser")
        for element in soup.find_all(
            [
                "script",
                "style",
                "iframe",
                "object",
                "embed",
                "svg",
                "math",
                "form",
                "link",
                "meta",
                "base",
                "noscript",
            ]
        ):
            element.decompose()
        for image in soup.find_all("img"):
            reference = str(image.get("src", ""))
            try:
                if image_count >= 50:
                    raise ConversionError("Only the first 50 supported images are included.")
                image_count += 1
                if fetcher:
                    payload, content_type, _ = fetcher.get(
                        urljoin(base_url, reference), 10 * 1024**2
                    )
                    if content_type not in ("image/jpeg", "image/png", "image/gif", "image/webp"):
                        raise ConversionError("An image has an unsupported content type.")
                    image_source = ctx.root / "asset.download"
                    image_source.write_bytes(payload)
                else:
                    image_source = local_path(raw_root, document.parent, reference)
                    if image_source.suffix.lower() not in (
                        ".jpg",
                        ".jpeg",
                        ".png",
                        ".gif",
                        ".webp",
                    ):
                        raise ConversionError("An image format is unsupported.")
                normalized = load_image(image_source, ctx.settings.max_pixels)
                name = f"image-{image_count}.png"
                normalized.save(prepared / name, format="PNG")
                image["src"] = name
            except ConversionError as exc:
                ctx.warnings.append(str(exc))
                image.decompose()
        for anchor in soup.find_all("a"):
            reference = str(anchor.get("href", ""))
            parts = urlsplit(reference)
            if reference.startswith("#"):
                continue
            if not fetcher and not parts.scheme and not parts.netloc:
                try:
                    linked = local_path(raw_root, document.parent, reference)
                    if linked.suffix.lower() in (".html", ".htm"):
                        if linked not in visited and linked not in queue:
                            queue.append(linked)
                except ConversionError:
                    ctx.warnings.append("A local link could not be included.")
                anchor.attrs.pop("href", None)
            elif fetcher:
                anchor["href"] = urljoin(base_url, reference)
        fragment = nh3.clean(
            str(soup.body or soup),
            tags=TAGS,
            attributes={
                "a": {"href", "id"},
                "img": {"src", "alt"},
                "*": {"id"},
                "td": {"colspan", "rowspan"},
                "th": {"colspan", "rowspan"},
            },
            url_schemes={"http", "https", "mailto"},
            link_rel=None,
        )
        fragments.append(fragment)
        if len(visited) > ctx.settings.max_archive_members:
            raise ConversionError("Too many linked HTML documents.")
    title = html.escape(options.title or "Converted document")
    attribution = (
        f'<p>Source: <a href="{html.escape(base_url, quote=True)}">{html.escape(base_url)}</a></p>'
        if base_url
        else ""
    )
    output = prepared / "index.html"
    output.write_text(
        f'<!doctype html><html><head><meta charset="utf-8"><title>{title}</title></head>'
        f"<body>{attribution}{''.join(fragments)}</body></html>",
        encoding="utf-8",
    )
    if not BeautifulSoup("".join(fragments), "html.parser").get_text(strip=True):
        raise ConversionError(
            "HTML contains no usable text; JavaScript-only pages are unsupported."
        )
    ctx.warnings.append(
        "Scripts and original CSS styling are removed; supported content is retained."
    )
    return output


def validate_epub(output: Path, ctx: Context) -> str:
    ctx.stage("Validating EPUB")
    try:
        with zipfile.ZipFile(output) as archive:
            if archive.read("mimetype") != b"application/epub+zip":
                raise ConversionError("Converter produced an invalid EPUB.")
            container = ElementTree.fromstring(archive.read("META-INF/container.xml"))
            package_path = next(
                node.attrib["full-path"]
                for node in container.iter()
                if node.tag.endswith("rootfile")
            )
            package = ElementTree.fromstring(archive.read(package_path))
            manifest = {
                item.attrib["id"]: posixpath.normpath(
                    posixpath.join(
                        posixpath.dirname(package_path), unquote(item.attrib["href"].split("#")[0])
                    )
                )
                for item in package.iter()
                if item.tag.endswith("}item")
            }
            names = set(archive.namelist())
            if not set(manifest.values()) <= names:
                raise ConversionError("EPUB contains missing package assets.")
            texts = [
                BeautifulSoup(archive.read(manifest[item.attrib["idref"]]), "html.parser").get_text(
                    " ", strip=True
                )
                for item in package.iter()
                if item.tag.endswith("}itemref")
            ]
            text = "\n\n".join(texts)
            if not text.strip():
                raise ConversionError("EPUB has no searchable reading text.")
            (ctx.root / "preview.txt").write_text(text[:30000], encoding="utf-8")
            toc = [
                node.get_text(" ", strip=True)
                for name in archive.namelist()
                if name.endswith((".html", ".xhtml"))
                for node in BeautifulSoup(archive.read(name), "html.parser").find_all(
                    ["h1", "h2", "h3"]
                )
            ]
            (ctx.root / "toc.txt").write_text("\n".join(toc[:100]), encoding="utf-8")
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError, StopIteration) as exc:
        raise ConversionError("Converter produced an invalid or incomplete EPUB package.") from exc
    ctx.run(["java", "-Xmx256m", "-jar", "/usr/share/java/epubcheck.jar", str(output)])
    return text


def ebook(source: Path, output: Path, options: Options, ctx: Context) -> None:
    ctx.stage("Creating EPUB")
    args = ["ebook-convert", str(source), str(output), "--epub-version", "3"]
    if options.title:
        args += ["--title", options.title]
    if options.author:
        args += ["--authors", options.author]
    ctx.run(args)
    validate_epub(output, ctx)


def convert(source: Path, output: Path, options: Options, ctx: Context) -> None:
    ctx.stage("Preparing HTML")
    ebook(prepare(source, options, ctx), output, options, ctx)
