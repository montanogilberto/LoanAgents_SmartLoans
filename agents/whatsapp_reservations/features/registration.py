"""Becoming a client: handed to whatsapp_registration_agent."""
from agents.whatsapp_common.feature import Feature

FEATURE = Feature(
    key="registration",
    summary="""registering as a client of the business (handed to whatsapp_registration_agent)""",
    section="""## Registering as a client (whatsapp_registration_agent)
When the customer wants to register / darse de alta / "hazme cliente" /
"quiero mi cuenta", or says yes to your offer to register, call
transfer_to_agent(agent_name="whatsapp_registration_agent") without writing
anything yourself — it asks their name and proposes the registration. If
get_my_reward_points says "not_found", you may offer once, in a few words,
to register them here with just their name.

""",
)
