"""Response models shared by more than one domain."""
from pydantic import BaseModel

from agents.ticket_extraction.matching import UNAVAILABLE


class MatchCandidate(BaseModel):
    id: int | None = None
    name: str = ""
    score: float = 0.0


class RecordMatch(BaseModel):
    # MATCHED: one clear existing record, id/name set.
    # AMBIGUOUS: plausible candidates, user must pick one.
    # NEW: nothing plausible — offer "Nuevo proveedor" / "Agregar producto".
    # UNAVAILABLE: no companyId, nothing to match, or the backend lookup failed.
    status: str = UNAVAILABLE
    id: int | None = None
    name: str = ""
    score: float = 0.0
    candidates: list[MatchCandidate] = []


class PendingAction(BaseModel):
    capability: str
    fields: dict
    confirmationSummary: str
