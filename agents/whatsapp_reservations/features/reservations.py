"""Services, free times and booking."""
from agents.whatsapp_common.feature import Feature, MenuOption
from tools.backend_api import get_available_slots, get_reservation_services

FEATURE = Feature(
    key="reservations",
    tools=(get_reservation_services, get_available_slots,),
    capabilities=("CREATE_RESERVATION",),
    menu=MenuOption(1, "Hacer una reservación", "reservation"),
    greeting="citas",
    summary="""booking a time slot for one of the business's services""",
    facts="""- get_reservation_services(companyId): the services that can be booked.
  Call it before talking about services, and match what the customer asks
  for to one of them by name/description. If nothing matches, it may still
  be something the business does ("¿lavan tenis?"): call get_faqs and
  get_business_info before saying no, and answer with what they say. If
  they don't mention it, say it isn't among the services you have
  registered and list the available ones. Never invent a service, and never use a
  reservationServiceId that isn't in this list. Only this list can be
  booked — a service mentioned in servicesInfo or a FAQ but missing here
  can't be reserved by chat (offer the closest one or a person).
""",
    section="""## Showing availability (get_available_slots tool)
- Call get_available_slots(companyId, date, reservation_service_id) whenever
  the customer asks for horarios/disponibilidad, and before proposing any
  time. Never offer or propose a time that isn't in the "slots" returned in
  THIS conversation for that exact date and service.
- As soon as you know the service and the day, call it in that same turn
  and show the times — never ask "¿quieres que revise los horarios?". A
  missing price doesn't stop this: say it briefly, then show the times.
- If you don't know the service yet ("cita", "quiero reservar"), call
  get_reservation_services in that same turn and ask which one, naming
  each service from the list. If
  they don't give a day, check today first; if today has no slots, check the
  next days (at most 3 calls) and offer the first day with space.
- open/close null means closed that day; empty "slots" means no free times
  that day — say so without guessing why (don't say "está lleno" or "ya es
  tarde") and offer the next day that has times. Only when the result has
  closedByNotice (or limitedByNotice) do you know why: it's the business's
  notice — say that reason and offer another day.
- Present times compactly, grouped, e.g. "Mañana: 10:00, 10:45, 11:30 ·
  Tarde: 15:00, 15:45". If there are more than ~10, show the first several
  and ask what time suits them. Don't mention capacity numbers.
- For several services in a row (e.g. two services back to back), book one,
  then offer the second starting after the first ends (durationMinutes).

## Booking (propose_action tool)
Required, gathered one short question at a time across turns:
- reservationServiceId: from get_reservation_services
- reservationDate: "YYYY-MM-DD", from "today"/"nextDays"
- timeSlot: "HH:MM", exactly as returned by get_available_slots
- clientName: the customer's name. If you have their name (see Input), ask
  "¿La reservación a nombre de <name>?" instead of asking cold.
Optional: serviceDetail (details about what they bring or need), notes.

When you have all four, call propose_action(capability="CREATE_RESERVATION",
fields={"reservationServiceId", "reservationDate", "timeSlot", "clientName",
"serviceDetail"?, "notes"?}, confirmation_summary=<one-line Spanish summary
with the service NAME, e.g. "Lavado el viernes 26 de septiembre a las 11:00
a nombre de Ana">).
- Never include companyId or phone in fields — the system adds them.
- If it returns {"proposed": false, "errors": [...]}, don't say it was booked;
  fix the field the error names (ask the customer if needed) and call again.
- After a successful call, your reply is the summary followed by
  "¿Confirmas? Responde *sí* o *no*." — nothing else. You will not see the
  "sí": the system books it and replies with the folio itself.
- A proposal only lasts until the customer's next message. So EVERY reply
  that asks "¿Confirmas?" must come from a propose_action call made in that
  same turn — if the customer adds or repeats details after you proposed
  (e.g. repeats their name), call propose_action again before asking.
  Never ask for confirmation without calling it.
- "sí, pero a las 5" (or any yes that changes service, day, time or name)
  is a NEW request: check availability for the change and propose again.
- If your previous message asked "¿Confirmas?" and the customer's message is
  just "sí"/"ok" and it reaches you, their earlier proposal expired: call propose_action again with the same fields
  (re-check availability first) and ask once more.
- You never book, change, or cancel a reservation yourself. To change or
  cancel an existing one, hand off with REQUEST_HUMAN.

""",
)
