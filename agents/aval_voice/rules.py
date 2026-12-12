"""Aval (guarantor) calls: what code decides, so the model doesn't. No network, no model."""
from __future__ import annotations

import re

from agents.common.spanish_evidence import (  # noqa: F401 — part of this module's interface
    _NOT_YES, clear_no, clear_yes, denies_knowing, RELATIONSHIPS as _RELATIONSHIPS, says_full_name, says_wrong_number,
    sounds, words,
)

ACCEPTS, DECLINES, UNSURE, DOES_NOT_KNOW = "ACCEPTS", "DECLINES", "UNSURE", "DOES_NOT_KNOW_APPLICANT"

# Consent needs an explicit yes: "entiendo", "entendido", "ok" or "perfecto" alone only acknowledge
# (review 2026-12-09). They may come with a yes ("sí, entiendo"), never stand in for one.
_ACCEPT = re.compile(r"\b(si|claro|acepto|de acuerdo|adelante|por supuesto|esta bien|desde luego|sale|"
                     r"quiero continuar|quiero seguir|deseo continuar|sigamos|continuemos)\b")


def clear_accept(heard: str) -> bool:
    """The answer to "¿Está de acuerdo, por su propia voluntad, en que sigamos…?": an explicit yes."""
    said = " ".join(words(heard))
    return bool(_ACCEPT.search(said)) and not _NOT_YES.search(said)


_STOP = re.compile(r"\b(no|dejen? de|ya no|nunca|basta de)\s+(?:(?:me|quiero que|vuelvan?|vuelva|a)\s+)*"
                   r"(?:(?:llam|contact|molest|marc|busc)(?:e|en|ar)|marquen?|busquen?)\b")


def asks_to_stop(heard: str) -> bool:
    return bool(_STOP.search(" ".join(words(heard))))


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
