"""Request/response models: /extract-id-fields, /validate-face."""
from pydantic import BaseModel


class ExtractIdRequest(BaseModel):
    # URL is preferred — smartloans_backend already uploads every capture to
    # its (public-read) blob container before this would ever run, so
    # fetching server-side avoids round-tripping the same multi-MB image as
    # base64 over the wire twice. base64 stays supported as a fallback for
    # callers that haven't uploaded yet.
    imageFrontUrl: str | None = None
    imageBackUrl: str | None = None
    imageFrontBase64: str | None = None
    imageBackBase64: str | None = None
    # 'INE' (default, older callers), 'Passport' or 'Driver License'.
    documentType: str = "INE"


class ExtractIdFields(BaseModel):
    nombre: str = ""
    domicilio: str = ""
    curp: str = ""
    claveElector: str = ""
    fechaNacimiento: str = ""
    # RFC-015: from the BACK's machine-readable zone. 9 / 13 digits or empty.
    cic: str = ""
    ocr: str = ""
    # RFC-015: last year of the front's "VIGENCIA" (valid through Dec 31), or empty.
    # Passport / license: the last year of its expiry date.
    vigencia: str = ""
    # Passport number / license number; empty for the INE (it has claveElector).
    documentNumber: str = ""


class ExtractIdResponse(BaseModel):
    fields: ExtractIdFields
    lowConfidenceFields: list[str] = []


class FaceAsset(BaseModel):
    """One captured asset. URL is preferred for the same reason as
    ExtractIdRequest — smartloans_backend has already uploaded every capture to
    the (public-read) blob container, so fetching server-side avoids
    round-tripping multi-MB media as base64."""
    url: str | None = None
    base64: str | None = None


class ValidateFaceRequest(BaseModel):
    # The five head positions captured during the liveness challenge. 'front'
    # is required; a session missing it cannot be judged at all.
    front: FaceAsset | None = None
    up: FaceAsset | None = None
    down: FaceAsset | None = None
    left: FaceAsset | None = None
    right: FaceAsset | None = None
    # Presence video and the INE portrait side. Both optional — the agent
    # degrades its verdict rather than erroring when they are absent.
    video: FaceAsset | None = None
    # The ID's portrait side. Named ineFront for compatibility; it holds the
    # passport data page or the license front when documentType says so.
    ineFront: FaceAsset | None = None
    documentType: str = "INE"


class FaceValidationCheck(BaseModel):
    name: str
    status: str = "CANNOT_ASSESS"             # PASS | FAIL | CANNOT_ASSESS
    detail: str = ""


class ValidateFaceResponse(BaseModel):
    isValid: bool
    confidence: float = 0.0
    # Richer signals for backend auditing — see the agent prompt/schema. All
    # optional so an older/degraded model response still validates.
    riskLevel: str = ""                       # LOW | MEDIUM | HIGH
    recommendedAction: str = "REVIEW_MANUALLY"  # APPROVE | REVIEW_MANUALLY | REJECT
    overallAssessment: str = ""
    checks: list[FaceValidationCheck] = []
    observedFeatures: dict = {}
    presentationAttackDetected: bool = False
    identityConsistencyScore: float = 0.0     # same person across poses
    ineSimilarityScore: float = 0.0           # that person vs. the INE
    livenessScore: float = 0.0                # real live human
    failureReasons: list[str] = []
    # Which assets actually reached the model, so a caller can tell a genuine
    # "failed validation" from "we only sent it two of the five poses".
    assetsEvaluated: list[str] = []
