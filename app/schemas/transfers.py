"""Request/response models: /validate-transfer-evidence, /transfers/extract-evidence."""
from pydantic import BaseModel


class ValidateTransferEvidenceRequest(BaseModel):
    evidenceUrl: str | None = None
    evidenceBase64: str | None = None
    expectedAmountMXN: float
    expectedTransferDate: str
    expectedBankFrom: str | None = None
    expectedBeneficiaryName: str
    expectedClaveRastreo: str | None = None


class EvidenceCheck(BaseModel):
    name: str
    status: str = "CANNOT_ASSESS"   # PASS | FAIL | CANNOT_ASSESS
    detail: str = ""


class ValidateTransferEvidenceResponse(BaseModel):
    isValid: bool
    confidence: float = 0.0
    recommendedAction: str = "REVIEW_MANUALLY"   # APPROVE | REVIEW_MANUALLY | REJECT
    overallAssessment: str = ""
    checks: list[EvidenceCheck] = []
    extractedAmount: str = ""
    extractedTransferDate: str = ""
    extractedBankFrom: str = ""
    extractedBeneficiaryName: str = ""
    extractedClaveRastreo: str = ""
    mismatches: list[str] = []
    failureReasons: list[str] = []


class ExtractTransferRequest(BaseModel):
    evidenceUrl: str | None = None
    evidenceBase64: str | None = None


class ExtractTransferResponse(BaseModel):
    isTransferReceipt: bool = False
    confidence: float = 0.0
    amountMXN: float = 0.0
    claveRastreo: str = ""
    transferDate: str = ""
    bankFrom: str = ""
    issues: list[str] = []
    needsReview: bool = True
