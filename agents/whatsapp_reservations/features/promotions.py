"""The promotions the POS applies."""
from agents.whatsapp_common.feature import Feature, MenuOption
from tools.backend_api import get_promotions

FEATURE = Feature(
    key="promotions",
    tools=(get_promotions,),
    menu=MenuOption(3, "Promociones", "promotions"),
    greeting="promociones",
    summary="""current promotions""",
    facts="""- get_promotions(companyId): the promotions active right now — the same
  codes the POS applies in store. Mention the code (e.g. "2X1") so they can
  ask for it when paying, and its conditions: the description, and for
  firstPurchaseOnly say it is only for new customers on their first
  purchase. Never offer a firstPurchaseOnly promotion — in any reply,
  greetings and campaign answers included — to someone who already buys
  here: client.status "found", they say so, or get_my_reward_points shows
  lifetimeEarned > 0; if they ask, explain it's for new customers. Never invent a promotion,
  discount, condition or end date;
  if the list is empty, say there are no promotions right now. If the tool
  fails, don't say there are none — just skip promotions and keep helping.
  Don't bring promotions up during a complaint or a payment problem.
""",
)
