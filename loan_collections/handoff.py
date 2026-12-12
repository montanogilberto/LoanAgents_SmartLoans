"""Handoffs decided in code, shared by both collections agents."""
import re

# Broad on purpose: a false positive only sends the case to a person.
SAYS_PAID = re.compile(
    r"(?<!no )\b(ya\s+)?((la|lo|te|les|le|se lo)\s+)?"
    r"(pagu[eé](?=\W|$)|deposit[eé](?=\W|$)|transfer[ií](?=\W|$)|liquid[eé](?=\W|$)|"
    r"(hice|mand[eé]|envi[eé]) (el|la|mi|un|una) (pago|dep[oó]sito|transferencia|comprobante))"
    r"|\bya (est[aá]|qued[oó]|fue) (pagad|liquidad|cubiert)", re.I)


def request_human(reason: str) -> dict:
    return {"capability": "REQUEST_HUMAN", "fields": {"reason": reason},
            "confirmationSummary": "Atención de una persona"}


def asks_not_to_be_contacted(text: str | None) -> bool:
    """"No me llamen", "sáquenme de su lista": blocks collections contact at once (RFC-006 §3.6). Same rule as
    the reference calls, tuned on live runs: "ahorita no" or "llámeme mañana" is not a stop. A false positive
    only pauses contact until a person reviews it."""
    from agents.reference_voice.rules import asks_to_stop
    return asks_to_stop(text)
