"""The edit plan: the single interface between AI planning and deterministic rendering.

Models (and humans) produce an EditPlan; only the renderer turns it into video.
"""

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, model_validator

SCHEMA_VERSION = 1


class ClipRole(StrEnum):
    HOOK = "hook"
    BODY = "body"
    CLOSER = "closer"


class Clip(BaseModel):
    asset: int = Field(description="Asset id")
    in_s: float = Field(ge=0)
    out_s: float = Field(gt=0)
    role: ClipRole = ClipRole.BODY
    speed: float = Field(default=1.0, gt=0.25, le=4.0)
    crop: Literal["auto", "center", "none"] = "auto"

    @model_validator(mode="after")
    def _ordered(self) -> "Clip":
        if self.out_s <= self.in_s:
            raise ValueError("clip out_s must be after in_s")
        return self

    @property
    def duration_s(self) -> float:
        return (self.out_s - self.in_s) / self.speed


class Caption(BaseModel):
    start_s: float = Field(ge=0)
    end_s: float = Field(gt=0)
    text: str = Field(min_length=1, max_length=120)
    style: str = "default"

    @model_validator(mode="after")
    def _ordered(self) -> "Caption":
        if self.end_s <= self.start_s:
            raise ValueError("caption end_s must be after start_s")
        return self


class Overlay(BaseModel):
    type: Literal["offer_code", "logo", "text_card"]
    at_s: float = Field(ge=0)
    duration_s: float = Field(default=2.5, gt=0)
    value: str


class Audio(BaseModel):
    track: str | None = None
    duck_under_speech: bool = True


class EditPlan(BaseModel):
    schema_version: Literal[1] = SCHEMA_VERSION
    aspect: Literal["9:16"] = "9:16"
    duration_target_s: float = Field(default=18, gt=3, le=90)
    clips: list[Clip] = Field(min_length=1)
    captions: list[Caption] = []
    overlays: list[Overlay] = []
    audio: Audio = Audio()

    @property
    def duration_s(self) -> float:
        return sum(c.duration_s for c in self.clips)

    @model_validator(mode="after")
    def _consistent(self) -> "EditPlan":
        total = self.duration_s
        for cap in self.captions:
            if cap.end_s > total + 0.05:
                raise ValueError(f"caption '{cap.text}' ends after the reel ({total:.2f}s)")
        for ov in self.overlays:
            if ov.at_s > total:
                raise ValueError(f"overlay at {ov.at_s}s starts after the reel ({total:.2f}s)")
        if self.clips[0].role != ClipRole.HOOK:
            raise ValueError("first clip must be the hook")
        return self
