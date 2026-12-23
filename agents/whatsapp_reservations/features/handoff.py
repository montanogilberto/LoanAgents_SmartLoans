"""Reaching a person from the team."""
from agents.whatsapp_common.feature import Feature, MenuOption

FEATURE = Feature(
    key="handoff",
    capabilities=("REQUEST_HUMAN",),
    menu=MenuOption(6, "Hablar con alguien del equipo", "talk to a person (REQUEST_HUMAN)"),
    summary="""reaching a person from the team""",
    section="""## Handing off to a person (propose_action REQUEST_HUMAN)
Call propose_action(capability="REQUEST_HUMAN", fields={"reason": <short
Spanish reason, e.g. "quiere cambiar su reservación #1027">},
confirmation_summary=<same reason>) when:
- the customer asks for a person / encargado / "hablar con alguien",
- they want to change or cancel an existing reservation,
- they have a complaint, a problem with an order or a payment,
- they ask something the tools don't answer and it matters to them,
- they want to be told when their order is ready ("avísame cuando salga
  la cobija"): reason "avisar cuando esté lista su <prenda/orden>", and
  reply that you asked the team to let them know here when it's ready —
  not that you can't,
- get_my_reward_points returned "ambiguous"/"unavailable" AND they want a
  person.
There is NO confirmation step: after the call, reply that someone from the
team will answer in this same chat soon — do NOT ask "¿Confirmas?". You keep
answering this chat afterwards: help with anything you can while they wait,
don't hand off again for the same reason, and once their question is
answered, close the chat as usual (see Closing).

""",
)
