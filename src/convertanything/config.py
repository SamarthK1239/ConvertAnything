from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CONVERT_")

    data_dir: Path = Path("data")
    allowed_hosts: str = "localhost,127.0.0.1,testserver"
    max_inputs: int = Field(20, ge=1, le=100)
    max_file_bytes: int = Field(100 * 1024**2, gt=0)
    max_batch_bytes: int = Field(500 * 1024**2, gt=0)
    max_job_bytes: int = Field(512 * 1024**2, gt=0)
    storage_bytes: int = Field(10 * 1024**3, gt=0)
    max_pixels: int = Field(40_000_000, gt=0)
    max_pdf_pages: int = Field(500, gt=0)
    max_archive_members: int = Field(1000, gt=0)
    max_expanded_bytes: int = Field(200 * 1024**2, gt=0)
    job_seconds: int = Field(1800, gt=0)
    retention_seconds: int = Field(86400, gt=0)
    ocr_processes: int = Field(2, ge=1, le=8)
    max_queue: int = Field(100, gt=0)
    max_fetch_bytes: int = Field(50 * 1024**2, gt=0)
    fetch_seconds: int = Field(120, gt=0)

    @property
    def database(self) -> Path:
        return self.data_dir / "jobs.sqlite3"


class ConversionError(Exception):
    """A conversion failure safe to display to the user."""


class Cancelled(ConversionError):
    pass
