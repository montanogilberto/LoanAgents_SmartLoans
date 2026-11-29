"""Request/response models: cash register review, expense categorization, client follow-up, order triage."""
from pydantic import BaseModel


class CashRegisterReviewRequest(BaseModel):
    companyId: int


class CashRegisterReviewResponse(BaseModel):
    status: str = "unavailable"          # balanced | discrepancy | unavailable
    differenceAmount: float = 0.0
    severity: str = "none"               # none | minor | moderate | severe
    explanation: str = ""
    suggestedActions: list[str] = []


class ExpenseCategorizeRequest(BaseModel):
    companyId: int
    description: str
    total: float
    paymentMethod: str = ""


class ExpenseCategorizeResponse(BaseModel):
    suggestedCategory: str = "Otro"
    isAnomaly: bool = False
    anomalyReason: str | None = None
    confidence: float = 0.0


class ClientFollowUpSuggestionRequest(BaseModel):
    clientId: int
    companyId: int


class ClientFollowUpSuggestionResponse(BaseModel):
    suggestedAction: str = ""
    riskStatus: str = "on_track"   # on_track | at_risk | default
    reasoning: str = ""


class OrderStaleEntry(BaseModel):
    orderId: int
    status: str
    ageMinutes: int


class OrderTriageResponse(BaseModel):
    summary: str = ""
    staleOrders: list[OrderStaleEntry] = []
