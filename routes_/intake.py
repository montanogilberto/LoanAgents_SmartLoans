"""GMO Ecosystem website: Business Intake analysis (logic in modules/intake.py)."""
from __future__ import annotations

from fastapi import APIRouter, Request

from modules import intake
from schemas.intake import AnalyzeRequest

router = APIRouter()


@router.post("/intake/analyze")
async def analyze(req: AnalyzeRequest, request: Request) -> dict:
    return await intake.analyze(req, request)
