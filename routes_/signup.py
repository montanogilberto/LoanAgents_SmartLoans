"""Public signup endpoints (no account yet, so nothing to bill): which service the visitor
wants, and what a new business sells from its menu. Bounded by input limits, a per-IP hourly
limit and timeouts. Read-only."""
from fastapi import APIRouter, Request

from modules import signup
from schemas.signup import (
    BusinessMenuRequest, BusinessMenuResponse, ServiceFinderRequest, ServiceFinderResponse,
)

router = APIRouter()


@router.post("/signup/service-finder", response_model=ServiceFinderResponse)
async def signup_service_finder(req: ServiceFinderRequest, request: Request) -> ServiceFinderResponse:
    return await signup.signup_service_finder(req, request)


@router.post("/signup/business-menu", response_model=BusinessMenuResponse)
async def signup_business_menu(req: BusinessMenuRequest, request: Request) -> BusinessMenuResponse:
    return await signup.signup_business_menu(req, request)
