"""Request/response models for routes_/intake.py."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


MAX_TEXT_CHARS = 2000


class AnalyzeRequest(BaseModel):
    text: str = Field(default="", max_length=MAX_TEXT_CHARS)
    url: str = Field(default="", max_length=500, description="The business owner's website (optional).")
    visitorId: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{8,64}$",
                                  description="Anonymous browser id: counts this visitor's AI tokens.")
    audioBase64: str | None = None
    audioMimeType: str | None = None
    language: Literal["en", "es"] = "en"
