"""WhatsApp conversation rules decided in code, not by the model: courtesy/goodbye detection,
conversation stage and outcome, reply cleanup (closing questions, promotions), agent routing.
Pure functions: no I/O, no state."""

import re

from agents.whatsapp_campaign.prompt import runs_campaign


_FEEDBACK_QUESTION = "te funcionó la respuesta"


_MORE_QUESTION = "hay algo más en lo que te pueda ayudar"


_YES_WORDS = {"1", "si", "sí", "sip", "simon", "ok", "va", "claro", "perfecto", "listo", "gracias", "👍"}


_NO_WORDS = {"2", "no", "nop", "nel"}


_OPTIONS_RE = re.compile(r"[ \t]*\n*[ \t]*1\.\s*S[ií]\s*\n\s*2\.\s*No\b[ \t]*")


_CLOSING_RE = re.compile(r"¿(te funcionó la respuesta|hay algo más en lo que te pueda ayudar)[^?\n]*\?", re.IGNORECASE)


_CLOSING_EXACT = {"te funcionó la respuesta": "¿Te funcionó la respuesta?",
                  "hay algo más en lo que te pueda ayudar": "¿Hay algo más en lo que te pueda ayudar?"}


def _drop_dangling(text: str) -> str:
    """"Mientras esperas," left alone once its question moved or went away
    (seen 4 times in 10 live runs, 2026-11-07)."""
    return re.sub(r"(?:^|(?<=[.!?\n]))[^.!?\n]*,\s*$", "", text).strip()


def _fix_closing_options(reply: str) -> str:
    """The dashboard (sp_whatsappAgentDashboard) matches the two closing
    questions word for word and reads "1. Sí / 2. No" as the answer to them,
    but Gemini sometimes adds words ("…ayudar, Gilberto?") or numbers other
    offers ("¿te paso con alguien?"). Put each closing question back to its
    exact text, last, with the options under it, and drop the options elsewhere."""
    text = _OPTIONS_RE.sub("", reply)
    asked = [_CLOSING_EXACT[m.group(1).lower()] for m in _CLOSING_RE.finditer(text)]
    if not asked:
        return _drop_dangling(re.sub(r"\n{3,}", "\n\n", text).strip())
    # One closing question, always last: written mid-paragraph, its options
    # ended up inside the sentence ("2. No Si gustas…").
    text = _drop_dangling(re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]{2,}", " ", _CLOSING_RE.sub("", text))).strip())
    return (text + "\n\n" if text else "") + asked[-1] + "\n1. Sí\n2. No"


def _answer_kind(message: str) -> str | None:
    """"yes"/"no" for a short reply to a 1/2 question, else None."""
    words = re.sub(r"[^\w\s👍]", " ", (message or "").lower()).split()
    if not words or len(words) > 4:
        return None
    if words[0] in _NO_WORDS:
        return "no"
    if words[0] in _YES_WORDS or "👍" in message:
        return "yes"
    return None


def _conversation_stage(prev_reply: str, message: str, reply: str,
                        capability: str | None) -> tuple[str, str | None]:
    prev, low = (prev_reply or "").lower(), (reply or "").lower()
    feedback = _answer_kind(message) if _FEEDBACK_QUESTION in prev else None
    if capability == "REQUEST_HUMAN":
        return "handoff", feedback
    if capability == "CREATE_RESERVATION":
        return "awaiting_confirmation", feedback
    if _FEEDBACK_QUESTION in low:
        return "feedback_asked", feedback
    if _MORE_QUESTION in low:
        return "more_asked", feedback
    # A goodbye: the customer said thanks/bye (not a "no" to "¿Te funcionó?"),
    # or declined more help, and the reply asks nothing.
    if "?" not in low and _closes_chat(prev_reply, message):
        return "closed", feedback
    if "?" not in low and "?" in prev and _answer_kind(message) == "no" and _FEEDBACK_QUESTION not in prev:
        return "closed", feedback
    return "open", feedback


# Goodbyes are told apart in code, not by the model: Gemini kept answering
# "Dios la bendiga, buenas noches" with "¿Hay algo más…?" and a promotion
# (2026-11-07). A message counts only if EVERY word is a courtesy word, so
# "gracias, ¿y el sábado abren?" is still a question.
_THANKS = {"gracias", "gracia", "grcia", "grcias", "gracis", "grasias", "grax", "grasia"}


_ACK_WORDS = _THANKS | {"ok", "okey", "okay", "oki", "va", "sale", "igualmente", "igual", "listo",
                        "perfecto", "bueno", "si", "sí", "claro", "excelente", "muchas", "mil", "bien",
                        "esta", "está", "asi", "así", "👍", "🙏"}


_FAREWELL_WORDS = _ACK_WORDS | {
    "muchísimas", "muchisimas", "buenas", "buena", "buen", "noches", "noche", "tardes", "tarde", "dias",
    "días", "dia", "día", "hasta", "mañana", "manana", "luego", "pronto", "nos", "vemos", "bye", "bay",
    "bai", "adios", "adiós", "chao", "chau", "que", "qué", "dios", "la", "le", "lo", "te", "les", "los",
    "bendiga", "bendice", "siempre", "ti", "usted", "a", "no", "muy", "amable", "amables", "es", "todo",
    "eso", "seria", "sería", "sera", "será", "saludos", "cuidese", "cuídese", "cuidate", "cuídate",
    "gusto", "un", "una", "el", "y", "o", "como", "de", "nada", "descanse", "descansa", "feliz", "fin",
    "semana", "por", "su", "tu", "atencion", "atención", "ayuda", "servicio", "ah"}


_CLOSING_ONLY_WORDS = _FAREWELL_WORDS - _ACK_WORDS - {
    "muchísimas", "muchisimas", "la", "le", "lo", "te", "les", "los", "a", "no", "es", "eso", "un",
    "una", "el", "y", "o", "como", "de", "que", "qué", "su", "tu", "por", "ti", "usted", "muy", "todo",
    "ah"}


def _courtesy_words(message: str) -> list[str] | None:
    """The message's words when it is ONLY courtesy (no question), else None."""
    text = (message or "").lower()
    if "?" in text or "¿" in text:
        return None
    words = re.sub(r"[^\w\s👍🙏]", " ", text).replace("👍", " 👍 ").replace("🙏", " 🙏 ").split()
    # "graciaas", "okk", "siii": stretched letters and typos are still thanks.
    words = [re.sub(r"([a-záéíóúñ])\1+", r"\1", w) for w in words]
    return words if words and len(words) <= 14 and all(w in _FAREWELL_WORDS for w in words) else None


def _is_ack(message: str) -> bool:
    """"ok", "gracias", "👍", a ❤️ — nothing to answer once the chat is closed."""
    if _is_reaction(message):
        return True
    words = _courtesy_words(message)
    return bool(words) and len(words) <= 3 and all(w in _ACK_WORDS for w in words)


def _has_thanks(message: str) -> bool:
    words = re.sub(r"[^\w\s]", " ", (message or "").lower()).split()
    return any(re.sub(r"([a-záéíóúñ])\1+", r"\1", w) in _THANKS for w in words)


def _is_closing_thanks(message: str) -> bool:
    """In a chat that already ended: thanks with a comment and no question —
    "Gracias y felicidades por pensar que será pronto" — needs no answer."""
    text = message or ""
    return "?" not in text and "¿" not in text and len(text.split()) <= 15 and _has_thanks(text)


def _is_reaction(message: str) -> bool:
    """A WhatsApp reaction, or a message of only emojis: never a question."""
    text = (message or "").strip()
    return text == "[reaction]" or (bool(text) and not re.search(r"[\w?¿]", text))


def _is_farewell(message: str) -> bool:
    """Thanks or a goodbye and nothing else: "Dios la bendiga, nos vemos", "Es todo mañana, gracias"."""
    words = _courtesy_words(message)
    return bool(words) and any(w in _CLOSING_ONLY_WORDS or w in _THANKS for w in words) \
        or bool(words) and len(words) >= 2 and "bien" in words


_NAME_PART = re.compile(r"^[a-záéíóúüñ][a-záéíóúüñ'.-]{0,14}$", re.IGNORECASE)


def _clean_customer_name(name: str | None) -> str | None:
    """The WhatsApp profile name if it reads as a person's name, else None.
    "salvadoorvalenzuela" (a username) was used to greet a customer; one
    unreadable word drops the whole name, so the agent just doesn't use one."""
    parts = re.sub(r"[^\w\s'.-]", " ", name or "").split()
    if not parts or len(parts) > 4 or not all(_NAME_PART.match(p) for p in parts):
        return None
    if all(p.islower() for p in parts):
        parts = [p[:1].upper() + p[1:] for p in parts]
    return " ".join(parts)


def _closes_chat(prev_reply: str, message: str) -> bool:
    """The customer is ending the chat. Not a "no" to "¿Te funcionó?": it didn't
    work. "Sí, muy bien, gracias" to "¿algo más?" is thanks, not a request
    (a customer who wants more says what, or just "sí")."""
    if not _is_farewell(message):
        return False
    prev = (prev_reply or "").lower()
    if _FEEDBACK_QUESTION in prev and _answer_kind(message) == "no":
        return False
    return True


def _message_outcome(prev_reply: str, message: str, capability: str | None,
                     classified: str | None) -> str | None:
    """Explicit answers and hand-offs are decided here. Whether a message shows
    the previous answer served ("en un rato paso") is the classifier's call,
    made against that answer: a bare "gracias" or goodbye is politeness, not
    success, so code never infers implicit_positive from courtesy words."""
    if capability == "REQUEST_HUMAN":
        return "escalated"
    if _FEEDBACK_QUESTION in (prev_reply or "").lower() and _answer_kind(message):
        return "explicit_positive" if _answer_kind(message) == "yes" else "explicit_negative"
    return classified


_ANY_MORE_QUESTION = re.compile(r"¿[^?¿]*\balgo más\b[^?¿]*\?", re.IGNORECASE)


def _without_any_more_question(reply: str) -> str:
    """The reply without "¿Hay algo más…?". When that was all it said (after sending the QR), the
    question stays: removing it left an empty reply, and the backend sends nothing for one (2026-12-23)."""
    rest = _ANY_MORE_QUESTION.sub("", reply).strip()
    return (_drop_dangling(rest) if _OPTIONS_RE.sub("", rest).strip() else _OPTIONS_RE.sub("", reply).strip()) or reply


# "Te responderán por aquí", "Ya pasé tu mensaje al equipo": a promise that a
# person will follow up. Gemini made one without proposing REQUEST_HUMAN in 1
# of 3 live runs (2026-11-07), so nobody was told — the route makes it true.
# Not a promise: machines ("equipos") or "no podremos atenderte" — a closure notice
# ("mantenimiento de equipos, por lo que no podremos atenderte") pushed staff (2026-12-16) —
# nor "el QR es personal… desde el que nos escribes" (2026-12-23): only "el personal" is the staff.
_PROMISES_A_PERSON = re.compile(
    r"(\bequipo\b|alguien|una persona|encargad\w*|\b(?:el|nuestro|del|al) personal)(?:(?!\bno (?:pod|pued))[^.?!\n]){0,90}"
    r"(contact\w*|respond\w*|comunic\w*|avis\w*|atender\w*|atiend\w*|escrib\w*|revis\w*)"
    r"|(pas[eéo]|pasar|notifiqu\w*|notifiqué|avis[eé]) (tu|su) (mensaje|caso|aviso|reporte)", re.IGNORECASE)


# Something the customer has to do or ask for first, so nobody was promised anything yet: "si necesitas
# que el equipo lo revise, avísame…", "envía tu comprobante para que el equipo lo revise". Giving the
# CLABE alerted the staff in 2 of 3 runs because of them (2026-12-23). A condition followed by a real
# promise ("si necesitas algo más, el equipo te responderá") only loses the condition.
_OFFER = re.compile(
    r"\bsi\b(?:(?!\bya (?:le|les|lo|la|avis|pas|ped|notif)|\w+rán?\b)[^.;?!\n])*?, *(?:por favor,? |solo |sólo )?"
    r"(?:av[ií]sa|dime|d[ií]nos|ind[ií]ca|escr[ií]be|h[aá]zme|h[aá]znos|con gusto te)[^.;?!\n]*"
    r"|\bsi\b[^.,;?!\n]*"
    r"|\b(?:env[ií]a|m[aá]nda|comp[aá]rte|compartir)(?:r|me|nos|lo|rme|rnos|rlo)?\b[^.;?!\n]{0,30}comprobante"
    r"[^.;?!\n]*?para que[^.;?!\n]*", re.IGNORECASE)


def _promises_a_person(reply: str) -> bool:
    """A statement (not an offer like "¿te paso con alguien?") that a person will follow up."""
    sentences = re.split(r"(?<=[.!?])\s+|\n+", reply or "")
    return any(_PROMISES_A_PERSON.search(_OFFER.sub("", s)) and "?" not in s for s in sentences)


_GOODBYE_FALLBACK = "¡Con gusto! Que estés muy bien. 😊"


_PROMO_SENTENCE = re.compile(r"[^.!?\n]*\b(promo\w*|c[oó]digo|descuento\w*)\b[^.!?\n]*[.!?]*", re.IGNORECASE)


def _goodbye_only(reply: str) -> str:
    """A goodbye reply without the closing questions or a promotion (Gemini
    still added "Le recordamos la promoción…" to 1 goodbye in 20, 2026-11-07)."""
    text = _CLOSING_RE.sub("", _OPTIONS_RE.sub("", reply))
    # Cut at the promotion, not just its sentence: what follows refers to it
    # ("¡No dudes en preguntar por ellas!", 2 of 3 live runs, 2026-11-09).
    promo = _PROMO_SENTENCE.search(text)
    text = text[:promo.start()] if promo else text
    text = _drop_dangling(re.sub(r"[ \t]{2,}", " ", text).strip())
    return text or _GOODBYE_FALLBACK


_NEW_CUSTOMER_PROMO = re.compile(
    r"[^.!?\n]*\b(promo\w*|c[oó]digo|2x1)\b[^.!?\n]*\b(primera compra|nuev[oa]s?|primera vez)\b[^.!?\n]*[.!?]*",
    re.IGNORECASE)


def _without_new_customer_promo(reply: str) -> str:
    """The goodbye kept selling a first-purchase-only 2x1 to whoever said "no"
    to "¿algo más?" (4 of 4 live runs, despite the prompt) — most of them are
    regulars. Other promotions stay."""
    return _drop_dangling(re.sub(r"[ \t]{2,}", " ", _NEW_CUSTOMER_PROMO.sub("", reply)).strip())


def _without_promotions(reply: str) -> str:
    return _drop_dangling(re.sub(r"\n{3,}", "\n\n", _PROMO_SENTENCE.sub("", reply)).strip())


# The campaign's own words (its ads' greetings included) and Meta's default
# greeting, which an ad click often arrives as.
_CAMPAIGN_WORDS = re.compile(
    r"autoservicio|24\s*h|24 horas|de noche|locker|casiller|red gmo|qr gmo|en mi zona|mi negocio|\bsocio",
    re.IGNORECASE)


_DEFAULT_GREETING = re.compile(r"learn more about your business|m[aá]s informaci[oó]n", re.IGNORECASE)


# Things only the company agent does: a chat in the campaign goes back to it for these.
_COMPANY_WORDS = re.compile(r"reserv|\bcita\b|apart[ae]r|\bpuntos\b", re.IGNORECASE)


def _whatsapp_route(company_id: int, client_status: str, message: str, ad_referral: dict | None,
                    previous_route: str | None, first_message: bool) -> str:
    """Which agent answers this message — decided here, never by the model.
    Clients of the company always get the company agent; the campaign agent is
    only for non-clients of a company running the campaign who write about it."""
    if not runs_campaign(company_id) or client_status in ("found", "ambiguous"):
        return "company"
    if ad_referral or _CAMPAIGN_WORDS.search(message or ""):
        return "campaign"
    if first_message and _DEFAULT_GREETING.search(message or ""):
        return "campaign"
    if previous_route == "campaign" and not _COMPANY_WORDS.search(message or ""):
        return "campaign"
    return "company"
