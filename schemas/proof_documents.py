"""Request/response models for routes_/proof_documents.py."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


AGENT_VERSION = "1"


MAX_BYTES = 10 * 1024 * 1024


class _Ine(BaseModel):
    name: str = Field(default="", max_length=200)
    address: str = Field(default="", max_length=400)
    curp: str = Field(default="", max_length=30)


class ProofRequest(BaseModel):
    documentBase64: str = Field(min_length=1, max_length=MAX_BYTES * 4 // 3 + 200)   # raw or data URL: image or PDF
    ine: _Ine
    maxAgeDays: int = Field(default=90, ge=1, le=365)


class ProofResponse(BaseModel):
    verdict: str                      # MATCH | REVIEW | MISMATCH | WRONG_DOCUMENT | UNREADABLE
    checks: dict[str, str]            # MATCH | PARTIAL | MISMATCH | MISSING
    addressParts: dict[str, str] = {}
    monthlyNetEstimate: float | None = None   # payroll only; a proposal, the SP computes the stored one
    # payroll only: debt already discounted from payroll (FONACOT, Infonavit, pensión); a proposal
    payrollDebt: dict | None = None
    reasons: list[str]
    confidence: float
    fields: dict
    agentName: str
    agentVersion: str = AGENT_VERSION
    contentHash: str


class GuarantorRequest(BaseModel):
    ineBase64: str = Field(min_length=1, max_length=MAX_BYTES * 4 // 3 + 200)
    # PAPER: a photo of the printed document signed by hand. SCREEN: the aval's signature drawn on
    # the phone when signing the guarantee by link (2026-12-09) — no paper, so no folio to read.
    contractBase64: str = Field(min_length=1, max_length=MAX_BYTES * 4 // 3 + 200)
    expectedName: str = Field(min_length=3, max_length=200)
    contractFolio: str = Field(min_length=8, max_length=64)
    signatureMode: Literal["PAPER", "SCREEN"] = "PAPER"
    # The aval's ID (2026-12-09): INE, PASSPORT or DRIVER_LICENSE (agents/id_document/document_types).
    documentType: str = Field(default="INE", max_length=40)


class GuarantorResponse(BaseModel):
    ineName: str                       # as read; the backend refuses the titular's own INE
    ineNameCheck: str
    contractNameCheck: str
    ineInForce: bool
    folioMatches: bool
    contractHasSignature: bool
    signaturesLookAlike: str           # SAME | DIFFERENT | UNCLEAR
    ineSignatureBox: list[float]       # [x0, y0, x1, y1] 0-1, for the backend's crop
    contractSignatureBox: list[float]
    confidence: float
    agentName: str
    agentVersion: str = AGENT_VERSION


class LoanSignatureResponse(GuarantorResponse):
    documentType: str                  # LOAN_CONTRACT | PROMISSORY_NOTE | UNKNOWN, as the agent read it
