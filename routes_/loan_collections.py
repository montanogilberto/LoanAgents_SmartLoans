"""Loan collections endpoints, server-to-server, X-Worker-Key only (logic in modules/loan_collections.py)."""
from __future__ import annotations

from fastapi import APIRouter, Depends

from modules import loan_collections
from schemas.loan_collections import ReminderRequest, WhatsAppRequest

router = APIRouter(prefix="/collections", dependencies=[Depends(loan_collections._authorized)])


@router.post("/reminder-preview")
async def reminder_preview(req: ReminderRequest) -> dict:
    return await loan_collections.reminder_preview(req)


@router.post("/whatsapp")
async def whatsapp(req: WhatsAppRequest) -> dict:
    return await loan_collections.whatsapp(req)
