"""Identity / KYC: INE field extraction and face validation."""
from fastapi import APIRouter

from modules import identity
from schemas.identity import ExtractIdRequest, ExtractIdResponse, ValidateFaceRequest, ValidateFaceResponse

router = APIRouter()


@router.post("/extract-id-fields", response_model=ExtractIdResponse)
async def extract_id_fields(req: ExtractIdRequest) -> ExtractIdResponse:
    """Reads a Mexican INE photo (front, optionally back) and extracts KYC
    fields via Gemini vision. smartloans_backend's Azure Document
    Intelligence path reliably fails on the front's watermark-obscured
    fields (Domicilio, CURP, Clave de Elector) — this is the alternative
    for exactly those fields, and is instructed to return an empty string
    rather than guess whenever a field isn't actually legible."""
    return await identity.extract_id_fields(req)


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
    return await identity.validate_face(req)
