"""SPEI transfer receipts: validation against declared details, and extraction for the cashier."""
from fastapi import APIRouter

from modules import transfers
from schemas.transfers import (
    ExtractTransferRequest, ExtractTransferResponse, ValidateTransferEvidenceRequest,
    ValidateTransferEvidenceResponse,
)

router = APIRouter()


@router.post("/validate-transfer-evidence", response_model=ValidateTransferEvidenceResponse)
async def validate_transfer_evidence(req: ValidateTransferEvidenceRequest) -> ValidateTransferEvidenceResponse:
    """Compares a comprobante photo against the DECLARED transfer details
    (amount/date/bank/beneficiary/clave de rastreo). Advisory only — this
    never activates a loan; the borrower's own confirmation (D5) still does
    that. A failure here should route to manual review, not silently pass."""
    return await transfers.validate_transfer_evidence(req)


@router.post("/transfers/extract-evidence", response_model=ExtractTransferResponse)
async def extract_transfer_evidence(req: ExtractTransferRequest) -> ExtractTransferResponse:
    """Reads a SPEI receipt to pre-fill the cashier's form. Advisory only: it never
    credits money, and anything unreadable comes back empty with needsReview=true."""
    return await transfers.extract_transfer_evidence(req)
