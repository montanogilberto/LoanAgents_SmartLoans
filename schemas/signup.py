"""Request/response models: /signup/service-finder, /signup/business-menu."""

from typing import Literal

from pydantic import BaseModel


class ServiceFinderTurn(BaseModel):
    role: Literal["assistant", "visitor"]
    text: str


class ServiceFinderRequest(BaseModel):
    conversation: list[ServiceFinderTurn]


class ServiceFinderResponse(BaseModel):
    status: Literal["recommend", "ask", "unsure"]
    reply: str
    service: str | None = None
    alternatives: list[str] = []
    options: list[str] = []


class BusinessMenuRequest(BaseModel):
    businessName: str | None = None
    url: str | None = None
    fileBase64: str | None = None
    mimeType: str | None = None
    fileName: str | None = None


class BusinessMenuItem(BaseModel):
    name: str
    price: float | None = None


class BusinessMenuCategory(BaseModel):
    name: str
    items: list[BusinessMenuItem] = []


class BusinessMenuResponse(BaseModel):
    readable: bool
    businessType: str = ""
    summary: str = ""
    categories: list[BusinessMenuCategory] = []
    itemCount: int = 0
    suggestedModules: list[str] = []
    questions: list[str] = []
