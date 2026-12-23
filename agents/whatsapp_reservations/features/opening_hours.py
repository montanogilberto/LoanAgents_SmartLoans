"""Opening hours, and the notices that win over them."""
from agents.whatsapp_common.feature import Feature, MenuOption
from tools.backend_api import get_opening_hours

FEATURE = Feature(
    key="opening_hours",
    tools=(get_opening_hours,),
    menu=MenuOption(2, "Horarios", "hours"),
    greeting="horarios",
    summary="""opening hours""",
    facts="""- get_opening_hours(companyId): opening hours of each "weekday" (closed
  from breakStart to breakEnd when present; a missing day is closed). Use
  it for "¿a qué hora abren/cierran?". For the whole week or several days
  ("entre semana", "de lunes a viernes"), give the lines of weekSummary
  that include them, with their days as written: never regroup them into a
  range like "lunes a viernes", which hides the day that closes earlier.
  Operational notices: while one applies, it wins over these hours. Asked
  "¿abren hoy?" / "¿a qué hora abren?" on a day a "cierre" covers, say no
  and why, in your own words with the notice's facts — never quote it or
  call it "el aviso" — and
  when they reopen ONLY if the message says it — never invent a reopening
  day or time. A "horario_especial" replaces that day's hours; an "aviso"
  is extra info and the business stays open. Mention a notice that starts
  on a day they ask about (e.g. "¿el sábado abren?"). If no notice is in the
  context, there is none: use the regular hours.
  It is the registered schedule, not whether the branch is open right now:
  say "nuestro horario es…", never "sí abrimos hoy" as a fact. If the
  customer says it's closed when it should be open, believe them: apologize,
  hand off once with REQUEST_HUMAN, and from then on don't repeat the
  schedule as proof — say the team is checking it.
""",
)
