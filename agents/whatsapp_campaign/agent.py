"""WhatsApp Campaign Agent — the location-validation campaign, split from the
company agent (whatsapp_reservations) on 2026-11-12.

modules/whatsapp_rules.py (_whatsapp_route) picks it for every message from someone who is NOT a client of
a company running the campaign and writes about it (ad click, campaign words,
or Meta's default greeting as the first message). Clients always get the
company agent. It records every interested person (RECORD_DEMAND_SIGNAL, as
soon as the service is known) and businesses offering space
(RECORD_LOCATION_HOST); the backend writes them, never this agent.
"""
from google.adk.agents import Agent
from google.adk.tools import FunctionTool

from agents.whatsapp_campaign.prompt import INSTRUCTION, runs_campaign
from agents.whatsapp_common.trusted_ids import _use_trusted_ids
from agents.whatsapp_registration import make_registration_agent
from tools.backend_api import (
    get_business_info, get_faqs, get_promotions, get_opening_hours, get_reservation_services,
)
from tools.model_errors import gemini_with_retry
from tools.pending_actions import make_propose_action
from tools.safe_tool import read_tool


def _actions(company_id) -> set[str]:
    return {"REQUEST_HUMAN"} | ({"RECORD_DEMAND_SIGNAL", "RECORD_LOCATION_HOST"} if runs_campaign(company_id) else set())


whatsapp_campaign_agent = Agent(
    name="whatsapp_campaign_agent",
    description=(
        "WhatsApp campaign for people who are not clients yet: the new laundry "
        "options being validated (autoservicio 24 h, lockers), the zone where "
        "they'd use them, their name and notice opt-in (RECORD_DEMAND_SIGNAL), "
        "and businesses offering space (RECORD_LOCATION_HOST)."
    ),
    model=gemini_with_retry("gemini-2.5-flash"),
    instruction=INSTRUCTION,
    tools=[
        FunctionTool(func=read_tool(get_business_info)),
        FunctionTool(func=read_tool(get_opening_hours)),
        FunctionTool(func=read_tool(get_reservation_services)),
        FunctionTool(func=read_tool(get_promotions)),
        FunctionTool(func=read_tool(get_faqs)),
        FunctionTool(func=make_propose_action(_actions)),
    ],
    before_tool_callback=_use_trusted_ids,
    # Same key as the company agent: both answer the same chat, and the route
    # reads the previous reply from it whichever one answered.
    output_key="whatsapp_reservations_reply",
    sub_agents=[make_registration_agent(parent_name="whatsapp_campaign_agent")],
)
