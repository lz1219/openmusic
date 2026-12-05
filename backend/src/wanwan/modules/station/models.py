from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field


class StationSong(BaseModel):
    source: Literal["netease", "tencent", "kugou", "qishui"]
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,200}$")
    name: str = Field(max_length=160, pattern=r"\S")
    artist: str = Field(max_length=160)
    album: str = Field(max_length=160)
    pic: str = Field(max_length=1600, pattern=r"^(https://|$)")
    duration: int | float | None = Field(ge=0, allow_inf_nan=False)


class StationSelection(BaseModel):
    songs: list[StationSong] = Field(min_length=1, max_length=12)


def load_snapshot(path: Path) -> StationSelection:
    return StationSelection.model_validate_json(path.read_bytes(), strict=True)
