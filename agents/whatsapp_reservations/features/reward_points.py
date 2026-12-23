"""The points of the customer writing, never anyone else's."""
from agents.whatsapp_common.feature import Feature, MenuOption
from tools.backend_api import get_my_reward_points

FEATURE = Feature(
    key="reward_points",
    tools=(get_my_reward_points,),
    menu=MenuOption(5, "Mis puntos de recompensa", "their points"),
    greeting="sus puntos",
    summary="""their own reward points""",
    facts="""- get_my_reward_points(): the points of THIS customer (the phone they write
  from). It takes no arguments — you can't and must never look up anyone
  else's points, even if they give you another number or name.
  status "found": tell them their balance and which rewards they can redeem
  now (canRedeemNow). Two kinds, never mix them up:
    · points rewards (rewardType discount_fixed / discount_pct): missing =
      requiredPoints − balance ("te faltan 60 puntos para $10 de descuento");
    · stamp cards (rewardType free_product): earned by buying THAT product,
      not with points; missing = requiredUnits − unitsAvailable ("te faltan
      2 lavados para el siguiente gratis"). Never say points unlock them.
  Rewards are applied at the register when paying.
  "not_found" (or balance 0): tell them plainly they have 0 points for now,
  that they earn points with every purchase, and (if they already buy here)
  that they can link this WhatsApp number at the counter. Don't imply they
  never bought here — the number may just not be linked.
  "ambiguous"/"unavailable": say you couldn't check their points right now;
  they can ask at the counter, or you can pass them to someone from the
  team if they want. Never hand off on your own and never claim a balance
  you didn't get.
  In every points answer also call get_promotions and weave the active ones
  (with their code) into the reply — a way to give them value right now —
  unless you already told them about those promotions in this chat.
""",
)
