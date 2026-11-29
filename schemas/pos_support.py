"""Request/response models: POS 'Soporte' chat topics (/support/pos-*)."""
from pydantic import BaseModel

from schemas.common import PendingAction


class PosClientsSupportRequest(BaseModel):
    conversationId: int
    companyId: int
    message: str
    clientId: int | None = None


class PosClientsSupportResponse(BaseModel):
    reply: str
    pendingAction: PendingAction | None = None


class PosIncomeSupportRequest(BaseModel):
    conversationId: int
    companyId: int
    message: str


class PosIncomeSupportResponse(BaseModel):
    reply: str
    pendingAction: PendingAction | None = None


class PosExpensesSupportRequest(BaseModel):
    conversationId: int
    companyId: int
    message: str


class PosExpensesSupportResponse(BaseModel):
    reply: str
    pendingAction: PendingAction | None = None


class PosAccountingSupportRequest(BaseModel):
    conversationId: int
    companyId: int
    message: str


class PosAccountingSupportResponse(BaseModel):
    reply: str


class PosRewardsSupportRequest(BaseModel):
    conversationId: int
    companyId: int
    message: str
    clientId: int | None = None


class PosRewardsSupportResponse(BaseModel):
    reply: str
