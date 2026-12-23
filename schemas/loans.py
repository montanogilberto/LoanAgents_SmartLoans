"""Request/response models: /negotiate, /analyze-proposal, /contract."""
from pydantic import BaseModel


class NegotiateRequest(BaseModel):
    conversationId: int
    borrowerId: int
    companyId: int
    message: str
    speakerRole: str = "borrower"
    # 'account' | 'contract' | 'legal' — routes to the Support Agent (GUÍA
    # for legal). None = free-form; lenders still get support (they never
    # negotiate against the assistant).
    topic: str | None = None


class NegotiateResponse(BaseModel):
    reply: str
    # Help video to show under the reply (smartloans_backend helpVideoId); None = no video.
    videoId: int | None = None


class AnalyzeProposalRequest(BaseModel):
    borrowerId: int
    companyId: int
    requestedAmount: float
    requestedRate: float
    requestedTermMonths: int


class RiskAssessment(BaseModel):
    score: int | None = None
    label: str = ""
    riskTier: str = "Unknown"
    recommendedRate: float | None = None
    reasoning: str = ""


class Recommendation(BaseModel):
    suggestedAmount: float | None = None
    suggestedRate: float | None = None
    suggestedTermMonths: int | None = None
    rationale: str = ""


class AnalyzeProposalResponse(BaseModel):
    creditScore: dict = {}
    loanHistory: list[dict] = []
    riskAssessment: RiskAssessment
    recommendation: Recommendation


class ContractRequest(BaseModel):
    conversationId: int
    loanId: int
    companyId: int
    borrowerClientId: int
    lenderClientId: int


class ContractResponse(BaseModel):
    status: str
    contractId: int | None = None
    message: str
