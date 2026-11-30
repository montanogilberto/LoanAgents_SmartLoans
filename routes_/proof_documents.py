"""Comprobante de domicilio / nómina / aval / firma vs INE, server-to-server, X-Worker-Key only (logic in modules/proof_documents.py)."""
from __future__ import annotations

from fastapi import APIRouter, Depends

from modules import proof_documents
from schemas.proof_documents import (
    GuarantorRequest, GuarantorResponse, LoanSignatureResponse, ProofRequest, ProofResponse,
)

router = APIRouter(prefix="/proof-documents", dependencies=[Depends(proof_documents._authorized)])


@router.post("/address", response_model=ProofResponse)
async def check_address(req: ProofRequest) -> ProofResponse:
    return await proof_documents.check_address(req)


@router.post("/payroll", response_model=ProofResponse)
async def check_payroll(req: ProofRequest) -> ProofResponse:
    return await proof_documents.check_payroll(req)


@router.post("/guarantor", response_model=GuarantorResponse)
async def check_guarantor(req: GuarantorRequest) -> GuarantorResponse:
    """The aval's INE (image 1) and signed guarantee document (image 2). Checks only; the backend
    compares the signature crops with OpenCV and decides. Nothing is stored or logged."""
    return await proof_documents.check_guarantor(req)


@router.post("/loan-signature", response_model=LoanSignatureResponse)
async def check_loan_signature(req: GuarantorRequest) -> LoanSignatureResponse:
    """The borrower's INE (image 1) and one hand-signed page of their loan contract or pagaré (image 2).
    Same checks as /guarantor: the backend compares the signature crops with OpenCV and decides.
    Nothing is stored or logged."""
    return await proof_documents.check_loan_signature(req)
