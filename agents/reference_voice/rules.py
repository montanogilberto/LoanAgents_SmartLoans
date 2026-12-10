"""Personal references: what code decides, so the model doesn't. The call (reference_voice) and the WhatsApp chat
(reference_whatsapp) use these same rules (tests/test_reference_agents.py runs one matrix on both).

The answer is recorded ONCE and the backend compares the relationship with the one the client gave, so a doubtful
text is always asked again, never guessed."""
from __future__ import annotations

import re
from dataclasses import dataclass

from agents.common.spanish_evidence import denies_knowing, RELATIONSHIPS, says_wrong_number, words

KNOWS, DOES_NOT_KNOW, OPTED_OUT, REFUSED = "KNOWS", "DOES_NOT_KNOW", "OPTED_OUT", "REFUSED"
# The codes smartloans_backend stores (customerGuarantors.RELATIONSHIPS).
RELATIONSHIP_CODES = ("FAMILY", "FRIEND", "WORK", "NEIGHBOR", "OTHER")

# ── Not to be contacted again ──
_NOT_NOW = r"(?!(?:\s+\w+){0,2}\s+(?:ahorita|ahora|hoy|noche|tarde|temprano|momento|horas?|manana|mañana|domingos?)\b)"
_CONTACT = (r"(?:(?:llam|contact|molest|marc|mand|busc)(?:e|en|es|ar|arme)|escrib(?:a|an|as|ir|irme)|marquen?|busquen?|"
            r"(?:llam|contact|molest|marc|mand|busc)ando|escribiendo)")
_STOP = re.compile("|".join((
    # "ya no me llamen", "no me vuelvan a escribir", "no quiero que me contacten", "no me esté llamando"
    rf"\b(?:no|dejen? de|ya no|nunca|basta de)\s+(?:(?:me|quiero que|vuelvan?|vuelvas|vuelva|a|est[eé]n?|sigan?)\s+)*{_CONTACT}\b{_NOT_NOW}",
    # "no quiero / deseo recibir más llamadas"
    r"\bno (?:quiero|deseo|quisiera|me interesa) (?:volver a )?(?:recibir|mas|más)(?: \w+){0,2} (?:llamadas?|mensajes?|whats\w*|sms)\b",
    # "pónganme en la lista de exclusión", "lista de no llamar"
    r"\blista de (?:exclusion|no (?:llamar|contactar|molestar))\b",
    # "sáquenme de su lista", "bórrenme", "eliminen mi número"
    r"\b(?:saque|quite|borre|elimine|saca|quita|borra|elimina)n?(?:me\b|\s+(?:mi|este)\s+(?:numero|telefono|contacto|nombre)\b|\s+mis datos\b)",
)))
_STOP_WORD = re.compile(r"^(stop|baja|alto)$")


def asks_to_stop(text: str | None) -> bool:
    """Asked not to be contacted again. "Ahorita no" or "prefiero no responder" is not that: it blocks the phone
    for good."""
    said = " ".join(words(text))
    return bool(_STOP.search(said) or _STOP_WORD.match(said))


# ── Knowing the person ──
_KNOWS = re.compile(r"(?<!\bno )\b(?:(?:lo|la|le|los|nos)\s+)?(?:conozco|conocemos|ubico)\b")
_KNOWS_NEGATED = re.compile(r"\b(?:no|nunca|tampoco)\s+(?:(?:lo|la|le|los|nos)\s+)?(?:conozco|conocemos|ubico)\b")
_YES = re.compile(r"\b(?:si|claro|por supuesto|desde luego|correcto|asi es|conocid[oa])\b")
# A bare "no" to "¿conoce a…?". Any other "no" ("no quiero responder", "no me interesa") is not an answer to it.
# A clear refusal closes the reference and stops all contact with the person (user 2026-12-10).
_ANSWERING = r"(?:responder|contestar|decir|opinar|participar|involucrar|meter)\w*"
_REFUSES = re.compile(rf"\bprefiero no(?: {_ANSWERING}\b|$)|\bno (?:quiero|quisiera|deseo|voy a|me gustaria) {_ANSWERING}\b|"
                      r"\bno me interesa\b|\bno estoy interesad[oa]\b")
# Not now, or not this way: no insisting today, but it isn't a refusal.
_BUSY = re.compile(r"\bno puedo (?:hablar|responder|contestar|atender|ahorita|ahora)\w*|\bestoy (?:muy )?(?:ocupad[oa]|manejando|"
                   r"trabajando)\b|\b(?:mas tarde|en otro momento|otro dia|al rato|ahorita no)\b|"
                   r"\b(?:prefiero|quiero) no hablar\b|\bno quiero hablar\b")
_NOW = re.compile(r"\b(?:ahorita|ahora|hoy|por el momento|en este momento|por telefono|por llamada|por aqui|por este medio|"
                  r"por whatsapp)\b")
_BARE_NO = re.compile(r"^(?:no|nop|nel|para nada|negativo)(?: (?:no|para nada|la verdad|disculpe|lo siento))*$")


# ── The relationship ──
# The shared vocabulary, stricter where a wrong guess costs the reference: "es muy trabajador" or "compañero de
# escuela" is not work, "un conocido" is not a friend, "una mujer" is not family.
_PATTERNS = {
    "FAMILY": RELATIONSHIPS["familiar"].replace(r"mujer\b", r"(?<=mi )mujer\b|(?<=su )mujer\b|niet[oa]|prometid"),
    "FRIEND": r"\b(amig|amist|compadre|comadre)",
    "WORK": r"\b(trabaj(?:o|a|e|amos|aba|abamos|ando)\b|jef[ea]\b|coleg(?:a|as)\b|patron|emplead|soci[oa]s?\b|"
            r"oficina|laboral|chamba)",
    "NEIGHBOR": RELATIONSHIPS["vecindad"],
    # A relationship that is none of the four, named as such. Anything else is asked: "mi problema", "su contacto".
    "OTHER": r"\b(doctora?|dentista|medic[oa]|enfermer[oa]|maestr[oa]|profesora?|profe|alumn[oa]|estudiante|paciente|"
             r"client[ea]|caser[oa]|arrendador|arrendatari[oa]|inquilin[oa]|rentera|abogad[oa]|contadora?|"
             r"entrenadora?|pastor|sacerdote|padrin[oa]|madrina|ahijad[oa]|novi[oa]|exnovi[oa]|"
             r"compa[nñ]er[oa]s? de (?:la )?(?:escuela|clase|salon|universidad|prepa|secundaria|iglesia|equipo|cuarto))"
             r"|\b(?:de )?otra (?:manera|forma|relacion|cosa)\b|\bningun[oa] de (?:esas|esos|las|los)\b|^(?:si )?otr[oa]$",
}
_DENIED = re.compile(r"\b(?:no|nunca|tampoco)(?:\s+(?:soy|es|somos|son|fue|era|fuimos|tengo))?(?:\s+\w+){0,2}\s*$")
# The clause ends at punctuation or where the person corrects themselves: "no, soy su vecino", "no es mi vecino, es mi
# amigo", "…pero no es mi familiar. Es mi vecino".
_CLAUSES = re.compile(r"[^.,;:!?¿¡\n]+[?]?")
_TURN = re.compile(r"\b(?:pero|sino|aunque|mas bien|más bien)\b|(?<=\w)(?<!\bno)(?<!\bnunca)(?<!\btampoco)\s+(?=(?:es|soy|somos)\s+(?:mi|su|un|una|amig|vecin|famili)\b)",
                   re.I)


def stated_relationships(text: str | None) -> set[str]:
    """The relationships the person stated, as codes. One they denied or only asked about doesn't count."""
    found = set()
    for clause in _CLAUSES.findall(text or ""):
        if clause.endswith("?"):
            continue
        for part in _TURN.split(clause):
            said = " ".join(words(part))
            for code, rx in _PATTERNS.items():
                if any(not _DENIED.search(said[:m.start()]) for m in re.finditer(rx, said)):
                    found.add(code)
    return found


@dataclass(frozen=True)
class Evidence:
    """What the person's words show, before anything is decided."""
    stop: bool
    knows: bool             # "lo conozco", "sí"
    denies: bool            # "no lo conozco", "número equivocado", a bare "no"
    relationships: frozenset
    refuses: bool = False   # "prefiero no responder": final
    busy: bool = False      # "ahorita no puedo": nothing is recorded

    @property
    def contradicts(self) -> bool:
        """"No lo conozco, aunque trabajamos juntos": neither answer may be recorded."""
        return self.denies and (self.knows or bool(self.relationships))


def evidence(text: str | None) -> Evidence:
    said = " ".join(words(text))
    # A bare "¿quién es?" asks who we mean; "no sé quién es" does answer.
    without_question = re.sub(r"(?<!no se )\bquien es\b", " ", said)
    denies = (bool(_KNOWS_NEGATED.search(said)) or denies_knowing(without_question) or says_wrong_number(said)
              or bool(re.search(r"\bno me suena\b", said)) or bool(_BARE_NO.match(said)))
    affirmed = _KNOWS_NEGATED.sub(" ", said)
    refused, later = bool(_REFUSES.search(said)), bool(_NOW.search(said))
    return Evidence(stop=asks_to_stop(text), knows=bool(_KNOWS.search(affirmed) or _YES.search(affirmed)),
                    denies=denies, relationships=frozenset(stated_relationships(text)),
                    refuses=refused and not later, busy=bool(_BUSY.search(said)) or (refused and later))


def refuses(text: str | None) -> bool:
    """A clear refusal, and not a denial ("no la conozco, no me interesa" does answer)."""
    e = evidence(text)
    return e.refuses and not e.denies


def does_not_know(text: str | None) -> bool:
    """A plain denial, with nothing in the text against it."""
    e = evidence(text)
    return e.denies and not e.contradicts


def about_the_question(text: str | None) -> bool:
    """"Sí", "lo conozco. ¿Cuál es su horario?", "prefiero no responder": never only another topic."""
    said, e = " ".join(words(text)), evidence(text)
    return e.refuses or e.busy or bool(_KNOWS.search(_KNOWS_NEGATED.sub(" ", said))) or (e.knows and len(said.split()) <= 3)


def still_knows(before: bool, text: str | None) -> bool:
    """A chat's only memory: they said they know the person and haven't taken it back."""
    e = evidence(text)
    return not e.denies and (before or e.knows)


def check(answer: str, model_relationship: str | None, text: str | None,
          knew: bool = False) -> tuple[str | None, str | None]:
    """(answer, relationship code) with evidence in the person's own words, or (None, why not): "relationship" or
    "knows" = ask it; "busy" = don't, now; "stop_not_said". The model only chooses between several relationships the
    person said. text = what answers the last question; knew = earlier in the chat they said they know the person."""
    e = evidence(text)
    if e.stop:
        return OPTED_OUT, None
    if e.refuses and not e.denies:       # whatever the model called it (simulated calls: OPTED_OUT)
        return REFUSED, None
    if e.busy and not e.denies and not e.relationships:
        return None, "busy"
    if answer == OPTED_OUT:
        return None, "stop_not_said"
    if e.contradicts or (e.denies and knew):
        return None, "knows"
    if answer == DOES_NOT_KNOW:
        return (DOES_NOT_KNOW, None) if e.denies else (None, "knows")
    if answer != KNOWS or e.denies:
        return None, "knows"
    if len(e.relationships) == 1:
        return KNOWS, next(iter(e.relationships))
    if model_relationship in e.relationships:
        return KNOWS, model_relationship
    return None, "relationship" if e.knows or knew or e.relationships else "knows"


# ── Said as written ([ABOGADO]: the notice must be approved before the switch is on) ──
ASK_RELATIONSHIP = "¿Qué relación tienen: familiar, amistad, trabajo, vecindad u otra?"


def say_why(applicant: str, company: str) -> str:
    return (f"Gracias. Le llamo porque {applicant} le registró como referencia personal en {company}. Solo quiero "
            "confirmar si se conocen; no le pedimos dinero ni datos, y no le convierte en aval. ¿Conoce a esta persona, "
            "y qué relación tienen?")


SAY_RESULT = {
    KNOWS: "Muchas gracias, registré su respuesta. No tiene que hacer nada más. Que tenga buen día.",
    DOES_NOT_KNOW: "Entendido, registré que no conoce a esta persona. Disculpe la molestia. Que tenga buen día.",
    REFUSED: "Entendido, no hay ningún problema. No le volveremos a contactar como referencia. Gracias por su tiempo.",
    OPTED_OUT: "Entendido, no le volveremos a contactar como referencia. Disculpe la molestia.",
}
