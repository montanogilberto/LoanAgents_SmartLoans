"""SPEI transfer receipts: validation against declared details, and extraction for the cashier."""
import json
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException
from google.genai.types import Content, Part

from agents.transfer_extraction.reconcile import review_extraction
from modules.media import _resolve_image
from modules.agent_runtime import _json_output, _run_agent_once, _evidence_runner, _transfer_extraction_runner
from schemas.transfers import (
    EvidenceCheck, ExtractTransferRequest, ExtractTransferResponse, ValidateTransferEvidenceRequest,
    ValidateTransferEvidenceResponse,
)

router = APIRouter()


@router.post("/validate-transfer-evidence", response_model=ValidateTransferEvidenceResponse)
async def validate_transfer_evidence(req: ValidateTransferEvidenceRequest) -> ValidateTransferEvidenceResponse:
    """Compares a comprobante photo against the DECLARED transfer details
    (amount/date/bank/beneficiary/clave de rastreo). Advisory only — this
    never activates a loan; the borrower's own confirmation (D5) still does
    that. A failure here should route to manual review, not silently pass."""
    evidence_bytes = await _resolve_image(req.evidenceUrl, req.evidenceBase64)
    if not evidence_bytes:
        raise HTTPException(status_code=400, detail="evidenceUrl or evidenceBase64 is required")

    context = {
        "expectedAmountMXN": req.expectedAmountMXN,
        "expectedTransferDate": req.expectedTransferDate,
        "expectedBankFrom": req.expectedBankFrom,
        "expectedBeneficiaryName": req.expectedBeneficiaryName,
        "expectedClaveRastreo": req.expectedClaveRastreo,
    }
    parts = [
        Part(text=f"Context: {json.dumps(context)}"),
        Part(text="Comprobante photo is attached below."),
        Part.from_bytes(data=evidence_bytes, mime_type="image/jpeg"),
    ]
    message = Content(role="user", parts=parts)

    user_id = f"evidence-{uuid.uuid4()}"
    state = await _run_agent_once(_evidence_runner, app_name="loan_agents_evidence", user_id=user_id, message=message,
                                  state={"transfer_evidence_result": "{}"})
    raw, result = _json_output(state, "transfer_evidence_result")

    if not result:
        # Fail closed, same convention as /validate-face — an unusable model
        # response must not read as a passed evidence check.
        return ValidateTransferEvidenceResponse(
            isValid=False,
            recommendedAction="REVIEW_MANUALLY",
            overallAssessment="Validation agent returned no usable result.",
            failureReasons=["Validation agent returned no usable result."],
        )

    checks = [
        EvidenceCheck(name=c.get("name", ""), status=str(c.get("status", "CANNOT_ASSESS")), detail=c.get("detail", ""))
        for c in result.get("checks", []) if isinstance(c, dict)
    ]
    return ValidateTransferEvidenceResponse(
        isValid=bool(result.get("isValid", False)),
        confidence=float(result.get("confidence", 0.0) or 0.0),
        recommendedAction=str(result.get("recommendedAction", "REVIEW_MANUALLY") or "REVIEW_MANUALLY"),
        overallAssessment=str(result.get("overallAssessment", "") or ""),
        checks=checks,
        extractedAmount=str(result.get("extractedAmount", "") or ""),
        extractedTransferDate=str(result.get("extractedTransferDate", "") or ""),
        extractedBankFrom=str(result.get("extractedBankFrom", "") or ""),
        extractedBeneficiaryName=str(result.get("extractedBeneficiaryName", "") or ""),
        extractedClaveRastreo=str(result.get("extractedClaveRastreo", "") or ""),
        mismatches=result.get("mismatches", []),
        failureReasons=result.get("failureReasons", []),
    )


@router.post("/transfers/extract-evidence", response_model=ExtractTransferResponse)
async def extract_transfer_evidence(req: ExtractTransferRequest) -> ExtractTransferResponse:
    """Reads a SPEI receipt to pre-fill the cashier's form. Advisory only: it never
    credits money, and anything unreadable comes back empty with needsReview=true."""
    evidence_bytes = await _resolve_image(req.evidenceUrl, req.evidenceBase64)
    if not evidence_bytes:
        raise HTTPException(status_code=400, detail="evidenceUrl or evidenceBase64 is required")

    message = Content(role="user", parts=[
        Part.from_bytes(data=evidence_bytes, mime_type="image/jpeg"),
        Part(text="Lee este comprobante de transferencia."),
    ])
    user_id = f"transfer-{uuid.uuid4()}"
    state = await _run_agent_once(_transfer_extraction_runner, app_name="loan_agents_transfer", user_id=user_id, message=message,
                                  state={"transfer_extraction_result": "{}"})
    raw, result = _json_output(state, "transfer_extraction_result")
    return ExtractTransferResponse(**review_extraction(result or {}, datetime.now(timezone(timedelta(hours=-7))).date()))
