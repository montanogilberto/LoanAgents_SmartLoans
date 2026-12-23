"""POS 'Soporte' chat: clients, income, expenses, accounting and rewards topics.
Multi-turn (session keyed by conversationId). Agents only PROPOSE writes; the backend executes
them after the person confirms. Server-to-server, X-Worker-Key only."""
from fastapi import APIRouter, Depends

from modules import pos_support, worker_auth
from schemas.pos_support import (
    PosAccountingSupportRequest, PosAccountingSupportResponse, PosClientsSupportRequest,
    PosClientsSupportResponse, PosExpensesSupportRequest, PosExpensesSupportResponse, PosIncomeSupportRequest,
    PosIncomeSupportResponse, PosRewardsSupportRequest, PosRewardsSupportResponse,
)

router = APIRouter(dependencies=[Depends(worker_auth.authorized)])


@router.post("/support/pos-clients", response_model=PosClientsSupportResponse)
async def support_pos_clients(req: PosClientsSupportRequest) -> PosClientsSupportResponse:
    """POS 'Soporte' chat, Clientes topic: helps a cashier/admin through the
    new-client registration wizard, and can PROPOSE creating a client when
    the message already gives every required field (see
    agents/pos_clients_support/prompt.py). Never executes the write itself —
    that's the backend's job, only after explicit confirmation."""
    return await pos_support.support_pos_clients(req)


@router.post("/support/pos-income", response_model=PosIncomeSupportResponse)
async def support_pos_income(req: PosIncomeSupportRequest) -> PosIncomeSupportResponse:
    """POS 'Soporte' chat, Income topic: explains recorded income using real
    data. Advisory only — never creates or edits an income record itself."""
    return await pos_support.support_pos_income(req)


@router.post("/support/pos-expenses", response_model=PosExpensesSupportResponse)
async def support_pos_expenses(req: PosExpensesSupportRequest) -> PosExpensesSupportResponse:
    """POS 'Soporte' chat, Expenses topic: explains recorded expenses using
    real data. Advisory only — never creates or edits an expense record itself."""
    return await pos_support.support_pos_expenses(req)


@router.post("/support/pos-accounting", response_model=PosAccountingSupportResponse)
async def support_pos_accounting(req: PosAccountingSupportRequest) -> PosAccountingSupportResponse:
    """POS 'Soporte' chat, Accounting topic: explains the real trial balance.
    Advisory only — never posts, edits, or voids a journal entry itself."""
    return await pos_support.support_pos_accounting(req)


@router.post("/support/pos-rewards", response_model=PosRewardsSupportResponse)
async def support_pos_rewards(req: PosRewardsSupportRequest) -> PosRewardsSupportResponse:
    """POS 'Soporte' chat, Rewards topic: a CLIENT (not staff) asking about
    their own loyalty points balance/history. Advisory only, and the agent
    is instructed to never look up any clientId other than req.clientId."""
    return await pos_support.support_pos_rewards(req)
