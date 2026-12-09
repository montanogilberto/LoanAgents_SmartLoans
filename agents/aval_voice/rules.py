"""Aval (guarantor) calls: what code decides, so the model doesn't. No network, no model."""
from __future__ import annotations

import difflib
import re
import unicodedata

ACCEPTS, DECLINES, UNSURE, DOES_NOT_KNOW = "ACCEPTS", "DECLINES", "UNSURE", "DOES_NOT_KNOW_APPLICANT"

_NOT_SPEECH = re.compile(r"<[^>]*>")


def words(text: str | None) -> list[str]:
    """Lowercase words without accents, but ñ stays ñ: "Peña" is not "Pena" (review 2026-12-09)."""
    text = _NOT_SPEECH.sub(" ", (text or "").lower()).replace("ñ", "\x01")
    text = unicodedata.normalize("NFD", text)
    plain = "".join(c for c in text if not unicodedata.combining(c)).replace("\x01", "ñ")
    return re.findall(r"[a-zñ]+", plain)


def sounds(word: str) -> str:
    """How a Spanish name sounds, so speech-to-text spellings match: "Nallely" said aloud is written
    "Nayeli" (prod 2026-12-09: the aval said her name and the check refused it). ll/y, z/s, c(e,i)/s,
    qu/k, gu(e,i)/g, v/b, silent h, a final y read as i, doubled letters."""
    w = word.replace("ch", "\x00")                     # keep ch apart from the silent h
    w = w.replace("ll", "y").replace("qu", "k").replace("v", "b").replace("z", "s").replace("h", "")
    w = re.sub(r"c(?=[ei])", "s", w).replace("c", "k").replace("\x00", "ch")
    w = re.sub(r"gu(?=[ei])", "g", w)                   # silent u: "Guillermo" / "Giyermo", "Miguel"
    w = re.sub(r"y(?=[^aeiou]|$)", "i", w)              # "Nayely" / "Nayeli", "Leny" / "Leni"
    return re.sub(r"([^r])\1+", r"\1", w)             # "Nallely" / "Naleli"; rr stays: "Carro" is not "Caro"


def says_full_name(heard: str, full_name: str | None) -> bool:
    """First name AND a surname. The surname is never told to the model before this,
    so it can't be fed to whoever answers: a "sí" alone isn't enough. Names are compared by how
    they sound (sounds), not by spelling: the words come from speech-to-text."""
    expected, said = words(full_name), words(heard)
    if len(expected) < 2 or re.search(r"\bno soy\b|equivocad|no vive|no se encuentra|no esta\b(?! bien)",
                                      " ".join(said)):
        return False

    heard_sounds = [sounds(w) for w in said]

    def has(word):
        target = sounds(word)
        return any(difflib.SequenceMatcher(None, target, w).ratio() >= 0.8 for w in heard_sounds)
    return has(expected[0]) and any(has(w) for w in expected[1:] if len(w) > 3)


_YES = re.compile(r"\b(si|claro|correcto|acepto|de acuerdo|adelante|por supuesto|entiendo|entendido|esta bien|"
                  r"exacto|asi es|desde luego|ok|okey|okay|va|sale|perfecto)\b")
# A yes with any of these isn't a clear yes: a person reviews it.
_NOT_YES = re.compile(r"\b(no|pero|depende|quiza|quizas|tal vez|creo|supongo|todavia|aun|pensar\w*|duda|dudas|"
                      r"obligad[oa]|obligan|forzad[oa]|presion\w*|amenaz\w*|miedo)\b")


def clear_yes(heard: str) -> bool:
    """A clear yes, including "entiendo": the answer to "¿le queda claro?"."""
    said = " ".join(words(heard))
    return bool(_YES.search(said)) and not _NOT_YES.search(said)


# Consent needs an explicit yes: "entiendo", "entendido", "ok" or "perfecto" alone only acknowledge
# (review 2026-12-09). They may come with a yes ("sí, entiendo"), never stand in for one.
_ACCEPT = re.compile(r"\b(si|claro|acepto|de acuerdo|adelante|por supuesto|esta bien|desde luego|sale|"
                     r"quiero continuar|quiero seguir|deseo continuar|sigamos|continuemos)\b")


def clear_accept(heard: str) -> bool:
    """The answer to "¿Está de acuerdo, por su propia voluntad, en que sigamos…?": an explicit yes."""
    said = " ".join(words(heard))
    return bool(_ACCEPT.search(said)) and not _NOT_YES.search(said)


# A clear refusal: "no", "mejor no", "no quiero", "no acepto". "No sé" / "no estoy seguro" is doubt, not a no.
_NO = re.compile(r"\b(no|nunca|para nada|negativo)\b")
_DOUBT = re.compile(r"\bno (se|lo se|estoy segur[oa]|sabria)\b")


def clear_no(heard: str) -> bool:
    """The person refused (review 2026-11-28, P2): a model's "no" needs this evidence too."""
    said = " ".join(words(heard))
    return bool(_NO.search(said)) and not _DOUBT.search(said) and not clear_yes(heard)


_DENIES_KNOWING = re.compile(r"\bno (lo |la |le )?(conozco|ubico|identifico)\b|\bno se quien\b|\bni idea\b|"
                             r"\bno tengo idea\b|\bnunca (lo |la )?(he )?(visto|conocido|oido)\b|\bquien es\b")


def denies_knowing(heard: str) -> bool:
    """"No lo conozco" and the like: the person does not know the applicant (review 2026-11-28, P3)."""
    return bool(_DENIES_KNOWING.search(" ".join(words(heard))))


_STOP = re.compile(r"\b(no|dejen? de|ya no|nunca|basta de)\s+(?:(?:me|quiero que|vuelvan?|vuelva|a)\s+)*"
                   r"(?:(?:llam|contact|molest|marc|busc)(?:e|en|ar)|marquen?|busquen?)\b")


def asks_to_stop(heard: str) -> bool:
    return bool(_STOP.search(" ".join(words(heard))))


_WRONG_NUMBER = re.compile(r"numero equivocado|se equivoc|\bno soy (esa|ese|la|el|quien)\b|no conozco a nadie")


def says_wrong_number(heard: str) -> bool:
    return bool(_WRONG_NUMBER.search(" ".join(words(heard))))


# The options of the app's Aval step (CreditProfileWizardRules.RELATIONSHIPS).
_RELATIONSHIPS = {
    "familiar": r"\b(herman|mama\b|papa\b|padre|madre|hij[oa]|espos|marido|mujer\b|prim[oa]|ti[oa]s?\b|abuel|"
                r"cunad|sobrin|suegr|yerno|nuera|famili|padrastro|madrastra|pareja)",
    "amistad": r"\b(amig|amist|compadre|comadre|conocid)",
    "trabajo": r"\b(trabaj|jef[ea]|coleg|companer|patron|emplead|soci[oa]|oficina|laboral)",
    "vecindad": r"\b(vecin)",
}


def relationship_check(declared: str | None, heard: str) -> str:
    """MATCH | DIFFERENT | UNCLEAR | NOT_COMPARED. The model never sees `declared`."""
    if (declared or "").strip().lower() not in _RELATIONSHIPS:
        return "NOT_COMPARED"
    said = " ".join(words(heard))
    found, denied = set(), set()
    for k, rx in _RELATIONSHIPS.items():
        for m in re.finditer(rx, said):
            # "no soy su familiar", "no es mi vecino", "no somos amigos": that relation is denied.
            before = said[max(0, m.start() - 22):m.start()]
            (denied if re.search(r"\bno\s+(soy|es|somos|son|fue|era|tengo)\b(\s+\w+){0,2}\s*$", before) else found).add(k)
    declared_key = declared.strip().lower()
    if declared_key in denied:
        return "DIFFERENT"
    found -= denied
    if not found:
        return "UNCLEAR"
    return "MATCH" if declared_key in found else "DIFFERENT"


# ── Spoken as written ──────────────────────────────────────────────────
# [ABOGADO] The obligation wording must be approved before this is switched on.

def say_why(applicant: str) -> str:
    return (f"Gracias. Le llamo porque {applicant} le propuso como su aval en una solicitud de préstamo. "
            "¿Conoce a esta persona, y qué relación tienen?")


def say_obligation(applicant_first: str) -> str:
    # Same message as the aval's page and the SMS (smartloans src/config/gmoRole.ts), user 2026-11-28.
    return (f"Ser aval significa que, si {applicant_first} no paga su préstamo, usted podría tener que responder por "
            "esa deuda, de acuerdo con el documento de garantía que firme. Esta llamada no le obliga a pagar ni lo "
            "convierte en aval. Para ser aval será necesario aceptar expresamente y firmar el documento de garantía "
            "en el enlace que le enviaremos. ¿Le queda claro?")


SAY_DECISION = "¿Está de acuerdo, por su propia voluntad, en que sigamos con el proceso para que sea aval?"
SAY_UNKNOWN = "Entendido. Se lo comunico al equipo para que lo revise. Disculpe la molestia."
SAY_RESULT = {
    # "Registrada su respuesta", never "confirmado": the call records interest; only the guarantee signed
    # by link creates an obligation (user 2026-11-28; signed on screen since 2026-12-09).
    ACCEPTS: "Gracias. Ha quedado registrada su respuesta afirmativa a esta invitación. Esto todavía no lo convierte "
             "en aval ni genera una obligación de pago. Eso solo podría ocurrir si posteriormente acepta y firma el "
             "documento de garantía en el enlace que le enviaremos; para firmarlo tenga a la mano una identificación "
             "vigente: INE, licencia de conducir o pasaporte. ¿Tiene alguna duda o comentario?",
    DECLINES: "Entiendo. Su decisión ha quedado registrada. No tiene ninguna obligación de continuar con este proceso. "
              "Gracias por su tiempo.",
    UNSURE: "Entendido, no tiene que decidir ahora. El equipo le dará seguimiento. ¿Tiene alguna duda o comentario?",
    DOES_NOT_KNOW: SAY_UNKNOWN,
}
