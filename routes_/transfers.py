"""SPEI transfer receipts: validation against declared details, and extraction for the cashier."""
import json
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException
from google.genai.types import Content, Part

from agents.transfer_extraction.reconcile import review_extraction
from modules.media import _resolve_image
from modules.agent_runtime import _one_turn_session, _session_service, _strip_json_fences, _evidence_runner, _transfer_extraction_runner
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
    async with _one_turn_session(
        app_name="loan_agents_evidence",
        user_id=user_id,
        session_id=str(uuid.uuid4()),
        state={"transfer_evidence_result": "{}"},
    ) as session:

        async for event in _evidence_runner.run_async(user_id=user_id, session_id=session.id, new_message=message):
            if event.is_final_response() and event.content:
                pass  # final text is read from session state via output_key below

        updated = await _session_service.get_session(app_name="loan_agents_evidence", user_id=user_id, session_id=session.id)
    raw = updated.state.get("transfer_evidence_result", "{}")
    try:
        result = json.loads(_strip_json_fences(raw)) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        result = {}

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
    async with _one_turn_session(
        app_name="loan_agents_transfer", user_id=user_id, state={"transfer_extraction_result": "{}"},
    ) as session:
        async for _event in _transfer_extraction_runner.run_async(
                user_id=user_id, session_id=session.id, new_message=message):
            pass
        updated = await _session_service.get_session(
            app_name="loan_agents_transfer", user_id=user_id, session_id=session.id)
    raw = updated.state.get("transfer_extraction_result", "{}")
    try:
        result = json.loads(_strip_json_fences(raw)) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        result = {}
    return ExtractTransferResponse(**review_extraction(result or {}, datetime.now(timezone(timedelta(hours=-7))).date()))
