"""smartScore payment capacity (shadow mode), server-to-server, X-Worker-Key only (logic in modules/smart_score.py)."""
from __future__ import annotations

from fastapi import APIRouter, Depends

from modules import smart_score
from schemas.smart_score import CapacityRequest, CapacityResponse

router = APIRouter(prefix="/smart-score", dependencies=[Depends(smart_score._authorized)])


@router.post("/capacity", response_model=CapacityResponse)
async def capacity(req: CapacityRequest) -> CapacityResponse:
    return await smart_score.capacity(req)
