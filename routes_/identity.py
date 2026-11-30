"""Identity / KYC: INE field extraction and face validation."""
import json
import time
import uuid

from fastapi import APIRouter, HTTPException
from google.genai.types import Content, Part

from agents.id_document.clave_elector import clean_clave_elector
from agents.id_document.curp import clean_curp
from agents.id_document.ine_ids import clean_ine_ids, clean_vigencia
from modules.media import _resolve_image
from modules.agent_runtime import _one_turn_session, _session_service, _strip_json_fences, _face_validation_runner, _id_extraction_runner
from schemas.identity import (
    ExtractIdFields, ExtractIdRequest, ExtractIdResponse, FaceAsset, FaceValidationCheck, ValidateFaceRequest,
    ValidateFaceResponse,
)

router = APIRouter()


@router.post("/extract-id-fields", response_model=ExtractIdResponse)
async def extract_id_fields(req: ExtractIdRequest) -> ExtractIdResponse:
    """Reads a Mexican INE photo (front, optionally back) and extracts KYC
    fields via Gemini vision. smartloans_backend's Azure Document
    Intelligence path reliably fails on the front's watermark-obscured
    fields (Domicilio, CURP, Clave de Elector) — this is the alternative
    for exactly those fields, and is instructed to return an empty string
    rather than guess whenever a field isn't actually legible."""
    front_bytes = await _resolve_image(req.imageFrontUrl, req.imageFrontBase64)
    if not front_bytes:
        raise HTTPException(status_code=400, detail="imageFrontUrl or imageFrontBase64 is required")
    back_bytes = await _resolve_image(req.imageBackUrl, req.imageBackBase64)

    user_id = f"idextract-{uuid.uuid4()}"
    async with _one_turn_session(
        app_name="loan_agents_id",
        user_id=user_id,
        session_id=str(uuid.uuid4()),
        state={"id_extraction_result": "{}"},
    ) as session:

        parts = [
            Part(text="FRONT image of the INE is attached below."),
            Part.from_bytes(data=front_bytes, mime_type="image/jpeg"),
        ]
        if back_bytes:
            parts.append(Part(text="BACK image of the INE is attached below."))
            parts.append(Part.from_bytes(data=back_bytes, mime_type="image/jpeg"))

        message = Content(role="user", parts=parts)

        async for event in _id_extraction_runner.run_async(user_id=user_id, session_id=session.id, new_message=message):
            if event.is_final_response() and event.content:
                pass  # final text is read from session state via output_key below

        updated = await _session_service.get_session(app_name="loan_agents_id", user_id=user_id, session_id=session.id)
    raw = updated.state.get("id_extraction_result", "{}")
    try:
        result = json.loads(_strip_json_fences(raw)) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        result = {}

    # CIC/OCR feed an INE authenticity check: a wrong digit count is blanked
    # (and flagged) instead of passed on — agents/id_document/ine_ids.py.
    cic, ocr, dropped = clean_ine_ids(result.get("cic", ""), result.get("ocr", ""))
    vigencia, vigencia_dropped = clean_vigencia(result.get("vigencia", ""))
    if vigencia_dropped:
        dropped.append("vigencia")
    # CURP: kept only when its check digit confirms the reading — agents/id_document/curp.py.
    curp, curp_flags = clean_curp(result.get("curp", ""), result.get("fechaNacimiento", ""))
    # Clave de elector: 18-character layout, cross-checked with the birth date and
    # the (check-digit-valid) CURP — agents/id_document/clave_elector.py.
    clave_elector, clave_flags = clean_clave_elector(
        result.get("claveElector", ""), result.get("fechaNacimiento", ""), curp,
    )
    fields = ExtractIdFields(
        nombre=result.get("nombre", ""),
        domicilio=result.get("domicilio", ""),
        curp=curp,
        claveElector=clave_elector,
        fechaNacimiento=result.get("fechaNacimiento", ""),
        cic=cic,
        ocr=ocr,
        vigencia=vigencia,
    )
    low_confidence = list(dict.fromkeys([*(result.get("lowConfidenceFields") or []), *dropped, *curp_flags, *clave_flags]))
    return ExtractIdResponse(fields=fields, lowConfidenceFields=low_confidence)


async def _resolve_asset(asset: FaceAsset | None) -> bytes | None:
    if asset is None:
        return None
    return await _resolve_image(asset.url, asset.base64)


@router.post("/validate-face", response_model=ValidateFaceResponse)
async def validate_face(req: ValidateFaceRequest) -> ValidateFaceResponse:
    """Reviews a whole onboarding evidence set at once: the five liveness head
    positions, the presence video, and the INE portrait.

    This is deliberately a second opinion, not a replacement for the on-device
    face-api.js check. That one compares two descriptors and cannot tell a live
    person from a phone held up to the camera, nor notice that all five "poses"
    are the same frame. Sending the whole set to a vision model catches exactly
    those cross-asset inconsistencies.
    """
    poses = {
        "front": req.front,
        "up": req.up,
        "down": req.down,
        "left": req.left,
        "right": req.right,
    }

    parts = []
    evaluated: list[str] = []

    for pose, asset in poses.items():
        data = await _resolve_asset(asset)
        if not data:
            continue
        parts.append(Part(text=f"{pose.upper()} face photo (labelled head position: {pose})."))
        parts.append(Part.from_bytes(data=data, mime_type="image/jpeg"))
        evaluated.append(pose)

    if "front" not in evaluated:
        print("[validate-face] REJECTED at input: no front face photo supplied")
        raise HTTPException(status_code=400, detail="front face photo is required")

    ine_bytes = await _resolve_asset(req.ineFront)
    if ine_bytes:
        parts.append(Part(text="INE portrait side (the government ID to match against)."))
        parts.append(Part.from_bytes(data=ine_bytes, mime_type="image/jpeg"))
        evaluated.append("ineFront")

    video_bytes = await _resolve_asset(req.video)
    if video_bytes:
        parts.append(Part(text="PRESENCE VIDEO recorded during the same session."))
        parts.append(Part.from_bytes(data=video_bytes, mime_type="video/mp4"))
        evaluated.append("video")

    started_at = time.monotonic()
    print(f"[validate-face] START assetsEvaluated={evaluated}")

    user_id = f"facevalidation-{uuid.uuid4()}"
    async with _one_turn_session(
        app_name="loan_agents_face",
        user_id=user_id,
        session_id=str(uuid.uuid4()),
        state={"face_validation_result": "{}"},
    ) as session:

        message = Content(role="user", parts=parts)
        async for event in _face_validation_runner.run_async(
            user_id=user_id, session_id=session.id, new_message=message
        ):
            if event.is_final_response() and event.content:
                pass  # final text is read from session state via output_key

        updated = await _session_service.get_session(
            app_name="loan_agents_face", user_id=user_id, session_id=session.id
        )
    elapsed_ms = int((time.monotonic() - started_at) * 1000)
    raw = updated.state.get("face_validation_result", "{}")
    try:
        result = json.loads(_strip_json_fences(raw)) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        result = {}

    # Fail closed. An unparseable or empty model response must not read as a
    # passed identity check.
    checks = [
        FaceValidationCheck(
            name=c.get("name", ""),
            status=str(c.get("status", "CANNOT_ASSESS")),
            detail=c.get("detail", ""),
        )
        for c in result.get("checks", [])
        if isinstance(c, dict)
    ]
    if not result:
        # Total failure — a human must look, don't silently reject or approve.
        print(
            f"[validate-face] NO RESULT ({elapsed_ms}ms) — agent returned "
            f"unusable output; raw={str(raw)[:300]!r} → REVIEW_MANUALLY"
        )
        return ValidateFaceResponse(
            isValid=False,
            confidence=0.0,
            riskLevel="HIGH",
            recommendedAction="REVIEW_MANUALLY",
            overallAssessment="Validation agent returned no usable result.",
            checks=checks,
            failureReasons=["Validation agent returned no usable result."],
            assetsEvaluated=evaluated,
        )

    # The verdict, for audit. This is a loan-gating KYC decision — log the
    # outcome, the three independent scores, the non-passing checks (FAIL vs
    # CANNOT_ASSESS kept distinct), and the reasons, so any approval/rejection
    # is traceable server-side without re-running the model.
    print(
        "[validate-face] VERDICT " + json.dumps({
            "elapsedMs": elapsed_ms,
            "isValid": bool(result.get("isValid", False)),
            "confidence": result.get("confidence"),
            "riskLevel": result.get("riskLevel"),
            "recommendedAction": result.get("recommendedAction"),
            "presentationAttackDetected": bool(result.get("presentationAttackDetected", False)),
            "identityConsistencyScore": result.get("identityConsistencyScore"),
            "ineSimilarityScore": result.get("ineSimilarityScore"),
            "livenessScore": result.get("livenessScore"),
            "assetsEvaluated": evaluated,
            "failChecks": [c.name for c in checks if c.status == "FAIL"],
            "cannotAssessChecks": [c.name for c in checks if c.status == "CANNOT_ASSESS"],
            "failureReasons": result.get("failureReasons", []),
        }, ensure_ascii=False)
    )

    observed = result.get("observedFeatures", {})
    return ValidateFaceResponse(
        isValid=bool(result.get("isValid", False)),
        confidence=float(result.get("confidence", 0.0) or 0.0),
        riskLevel=str(result.get("riskLevel", "") or ""),
        recommendedAction=str(result.get("recommendedAction", "REVIEW_MANUALLY") or "REVIEW_MANUALLY"),
        overallAssessment=str(result.get("overallAssessment", "") or ""),
        checks=checks,
        observedFeatures=observed if isinstance(observed, dict) else {},
        presentationAttackDetected=bool(result.get("presentationAttackDetected", False)),
        identityConsistencyScore=float(result.get("identityConsistencyScore", 0.0) or 0.0),
        ineSimilarityScore=float(result.get("ineSimilarityScore", 0.0) or 0.0),
        livenessScore=float(result.get("livenessScore", 0.0) or 0.0),
        failureReasons=result.get("failureReasons", []),
        assetsEvaluated=evaluated,
    )
