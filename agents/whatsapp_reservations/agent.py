"""WhatsApp Reservations Agent definition."""
from google.adk.agents import Agent
from google.adk.tools import FunctionTool

from agents.whatsapp_common.trusted_ids import _use_trusted_ids
from agents.whatsapp_registration import whatsapp_registration_agent
from agents.whatsapp_reservations.prompt import build_instruction
from tools.backend_api import (
    get_available_slots, get_business_info, get_faqs, get_machine_availability, get_my_reward_points,
    get_promotions, get_opening_hours, get_reservation_services,
)
from tools.operational_notices import fetch_active_notices, filter_slots
from tools.model_errors import gemini_with_retry
from tools.pending_actions import make_propose_action
from tools.safe_tool import read_tool, run_bounded


ACTIONS = frozenset({"CREATE_RESERVATION", "REQUEST_HUMAN", "SEND_CLIENT_QR"})


def _apply_operational_notices(tool, args, tool_context, tool_response):
    """get_available_slots never offers a slot inside a closure the business published
    as an operational notice (avisos operativos, POS): the day comes back empty with
    closedByNotice = the business's own message."""
    if tool.name != "get_available_slots" or not isinstance(tool_response, dict):
        return None
    notices = fetch_active_notices(tool_context.state.get("wa_company_id"), tool_context.state.get("wa_branch_id"))
    filtered = filter_slots(tool_response, notices)
    return filtered if filtered is not tool_response else None


async def _apply_notices_off_loop(tool, args, tool_context, tool_response):
    if tool.name != "get_available_slots":
        return None
    try:
        return await run_bounded(_apply_operational_notices, tool, args, tool_context, tool_response)
    except TimeoutError:
        return None   # fails open, like any other failure to read the notices


whatsapp_reservations_agent = Agent(
    name="whatsapp_reservations_agent",
    description=(
        "WhatsApp assistant for a business's customers — reservations (catalog "
        "services + real free slots; PROPOSES, the backend books after \"sí\"), "
        "opening hours, the promotions the POS applies, business info (address + "
        "maps link) and FAQs, "
        "the sender's own reward points and client QR (SEND_CLIENT_QR), whether "
        "the self-service laundry machines are free right now, and "
        "handing off to a person (REQUEST_HUMAN). Answers business facts only from tools."
    ),
    model=gemini_with_retry("gemini-2.5-flash"),
    # The campaign block is added only for the companies running it (prompt.py).
    instruction=lambda ctx: build_instruction(ctx.state.get("wa_company_id")),
    # Read tools never crash the turn nor block the others: a backend timeout becomes "unavailable" for the model
    # (tools/safe_tool.py). propose_action reports its own validation errors.
    tools=[
        FunctionTool(func=read_tool(get_reservation_services)),
        FunctionTool(func=read_tool(get_opening_hours)),
        FunctionTool(func=read_tool(get_available_slots)),
        FunctionTool(func=read_tool(get_promotions)),
        FunctionTool(func=read_tool(get_business_info)),
        FunctionTool(func=read_tool(get_faqs)),
        FunctionTool(func=read_tool(get_my_reward_points)),
        FunctionTool(func=read_tool(get_machine_availability)),
        FunctionTool(func=make_propose_action(lambda _company_id: ACTIONS)),
    ],
    before_tool_callback=_use_trusted_ids,
    after_tool_callback=_apply_notices_off_loop,
    output_key="whatsapp_reservations_reply",
    # Same chat, same session: "quiero registrarme" is handed to it with
    # transfer_to_agent and it hands back anything else.
    sub_agents=[whatsapp_registration_agent],
)
