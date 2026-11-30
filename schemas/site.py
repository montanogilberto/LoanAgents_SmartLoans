"""Request/response models for routes_/site.py."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator


_VISITOR_ID = r"^[A-Za-z0-9_-]{8,64}$"


_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class VisitIn(BaseModel):
    visitorId: str = Field(pattern=_VISITOR_ID)
    path: str = Field(default="/", max_length=200)
    language: str = Field(default="en", max_length=5)
    referrer: str = Field(default="", max_length=300)


class AnalysisSummary(BaseModel):
    businessType: str = Field(default="", max_length=120)
    readiness: str = Field(default="", max_length=60)
    summary: str = Field(default="", max_length=1500)


class LeadIn(BaseModel):
    visitorId: str | None = Field(default=None, pattern=_VISITOR_ID)
    fullName: str = Field(min_length=2, max_length=120)
    email: str = Field(default="", max_length=160)
    phone: str = Field(default="", max_length=30)
    companyName: str = Field(default="", max_length=160)
    interestArea: str = Field(default="", max_length=120)
    message: str = Field(default="", max_length=2000)
    leadSource: Literal["ask_factory", "contact_form"]
    language: Literal["en", "es"] = "en"
    privacyConsentAccepted: bool
    analysis: AnalysisSummary | None = None
    website: str = Field(default="", max_length=200, description="Honeypot: real people leave it empty.")

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        v = v.strip()
        if v and not _EMAIL.match(v):
            raise ValueError("Invalid email.")
        return v

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str) -> str:
        v = v.strip()
        if v and len(re.sub(r"\D", "", v)) < 8:
            raise ValueError("Invalid phone.")
        return v


class LeadUpdate(BaseModel):
    status: Literal["new", "contacted", "qualified", "won", "lost"] | None = None
    notes: str | None = Field(default=None, max_length=4000)
