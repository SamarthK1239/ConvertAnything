import io
import stat
import zipfile
from collections.abc import Buffer, Iterator
from pathlib import Path


def tree_bytes(root: Path) -> int:
    total = 0
    for path in root.rglob("*"):
        try:
            info = path.stat(follow_symlinks=False)
        except FileNotFoundError:
            # Native tools and cleanup can remove a scratch file during inspection.
            continue
        if stat.S_ISREG(info.st_mode):
            total += info.st_size
    return total


class ZipBuffer(io.BytesIO):
    """Non-seekable ZIP output with bounded, drainable buffering."""

    def __init__(self) -> None:
        super().__init__()
        self.offset = 0

    def write(self, data: Buffer) -> int:
        written = super().write(data)
        self.offset += written
        return written

    def tell(self) -> int:
        return self.offset

    def seek(self, offset: int, whence: int = 0) -> int:
        raise io.UnsupportedOperation("Streaming output is not seekable")

    def drain(self) -> bytes:
        data = self.getvalue()
        super().seek(0)
        self.truncate(0)
        return data


def stream_zip(files: list[tuple[Path, str]]) -> Iterator[bytes]:
    buffer = ZipBuffer()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        for path, name in files:
            with path.open("rb") as source, archive.open(name, "w", force_zip64=True) as target:
                while chunk := source.read(65536):
                    target.write(chunk)
                    yield buffer.drain()
            yield buffer.drain()
    yield buffer.drain()
