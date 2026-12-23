"""Self-service machines, live."""
from agents.whatsapp_common.feature import Feature
from tools.backend_api import get_machine_availability

FEATURE = Feature(
    key="machines",
    tools=(get_machine_availability,),
    summary="""whether the self-service machines (lavadoras/secadoras) are free right now""",
    facts="""- get_machine_availability(): the business's self-service machines right
  now — state disponible / en_uso (minutesLeft ≈ minutes until it frees up,
  null if unknown) / fuera_de_servicio / sin_datos (no signal from it right
  now — it may be running; never call it broken). Call it every time they ask if
  there's a free lavadora/secadora, if one is busy, or how long until one
  frees up — it changes minute by minute, so never reuse an earlier result.
  Say how many of the kind they asked for are free and name them; if none
  is free, give the soonest one ("la Lavadora 2 se libera en unos 10 min");
  if no busy one has minutesLeft, say they're all in use without a time.
  Minutes are approximate — say "unos"/"aprox.". A machine fuera_de_servicio
  just isn't available; don't explain why. Answer what they asked, not a
  status report, and if they tell you what they see ("hay 4 lavadoras
  ocupadas"), don't contradict it. "no_machines" means this business
  has no machines connected: then a question like "¿hay lugar?" is about
  reservations, not machines. Machines are first come, first served — they
  can't be reserved by chat (only get_reservation_services can be booked).
""",
)
