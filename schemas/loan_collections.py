"""Request/response models for routes_/loan_collections.py."""

from __future__ import annotations

from pydantic import BaseModel, Field


class _Loan(BaseModel):
    companyId: int
    clientId: int
    loanId: int
    companyName: str = Field(max_length=120)
    firstName: str = Field(max_length=60)


class ReminderRequest(_Loan):
    contactsToday: int      # required on purpose: unknown history must not read as zero
    optedOut: bool


class WhatsAppRequest(_Loan):
    phone: str = Field(min_length=10, max_length=20)   # the channel's verified sender
    message: str = Field(min_length=1, max_length=2000)
