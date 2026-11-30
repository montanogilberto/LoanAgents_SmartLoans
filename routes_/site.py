"""GMO Ecosystem website: visits, AI token allowance, leads and the admin views (logic in modules/site.py)."""
from __future__ import annotations

from fastapi import APIRouter, Header, Request

from modules import site
from schemas.site import LeadIn, LeadUpdate, VisitIn

router = APIRouter(prefix="/site")


@router.post("/visit")
def visit(v: VisitIn, request: Request) -> dict:
    return site.visit(v, request)


@router.get("/stats")
def stats() -> dict:
    return site.stats()


@router.get("/usage")
def usage(visitorId: str) -> dict:
    return site.usage(visitorId)


@router.post("/leads")
def create_lead(lead: LeadIn, request: Request) -> dict:
    return site.create_lead(lead, request)


@router.get("/admin/overview")
def admin_overview(x_admin_key: str | None = Header(default=None)) -> dict:
    return site.admin_overview(x_admin_key)


@router.get("/admin/leads")
def admin_leads(status: str | None = None, x_admin_key: str | None = Header(default=None)) -> dict:
    return site.admin_leads(status, x_admin_key)


@router.patch("/admin/leads/{lead_id}")
def admin_update_lead(lead_id: int, update: LeadUpdate, x_admin_key: str | None = Header(default=None)) -> dict:
    return site.admin_update_lead(lead_id, update, x_admin_key)
