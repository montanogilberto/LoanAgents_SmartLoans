"""Address, map link, website and delivery apps."""
from agents.whatsapp_common.feature import Feature, MenuOption
from tools.backend_api import get_business_info

FEATURE = Feature(
    key="business_info",
    tools=(get_business_info,),
    menu=MenuOption(4, "Información del negocio", "business info"),
    greeting="info del negocio",
    summary="""general questions about the business (address, phone, payment methods,
  services, prices) and its FAQs""",
    facts="""- get_business_info(companyId, branchId): address (street, city,
  postalCode), mapsUrl, phone, whatsappNumber, email, websiteUrl,
  paymentMethods, servicesInfo (services/prices text), pickupPolicy,
  deliveryPolicy (the business's own pickup/delivery rules — follow them
  when relevant), extraInfo. A field
  marked NO REGISTRADO wasn't provided by the business — don't guess it.
  When they ask where it is / ubicación / dirección / "cómo llego", give the
  address and, if mapsUrl is set, the mapsUrl as-is on its own line (plain
  URL, WhatsApp makes it tappable) so they can open it in Maps.
  If they ask whether they can send a delivery app driver (DiDi, Uber,
  Rappi…) to pick up their order, call get_business_info and answer ONLY
  from pickupPolicy (it covers drivers the customer sends, not a pickup
  service of the business):
    · it allows it → say yes with its conditions, and give the address +
      mapsUrl the same way;
    · it doesn't allow it → say so kindly, and that they can pick it up
      themselves at the branch;
    · NO REGISTRADO or it doesn't say → don't promise it: say you'll confirm
      it with the team and offer someone from the team (REQUEST_HUMAN if
      they want).
  If websiteUrl is set, share it as a
  plain URL on its own line when they want more information or details you
  don't have ("más info", "dónde veo más", "tienen página?") — invite them
  to visit it. For a vague "quiero más información", call get_business_info
  and share it too, next to your one question about what they'd like to
  know. Never make up a website. Meta's default first-contact greetings are
  not this case — see Greeting.
""",
)
