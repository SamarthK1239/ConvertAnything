from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from convertanything.processes import Context


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)
    title: str = Field("", max_length=200)
    author: str = Field("", max_length=200)
    entry: str = Field("", max_length=300)
    url: str = Field("", max_length=2048)


class Runner(Protocol):
    def __call__(self, source: Path, output: Path, options: Options, ctx: Context) -> None: ...


@dataclass(frozen=True)
class Converter:
    id: str
    label: str
    category: str
    extensions: tuple[str, ...]
    output: str
    run: Runner
