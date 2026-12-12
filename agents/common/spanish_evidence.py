"""What a person said or wrote in Mexican Spanish, read by code: names, yes / no, not knowing someone, relationships.
Shared by the aval (aval_voice) and personal references (reference_voice, reference_whatsapp). No network, no model.
Words keep their ñ ("Peña" is not "Pena"), so a pattern with one must accept it: cu[nñ]ad."""
from __future__ import annotations

import difflib
import re
import unicodedata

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


_WRONG_NUMBER = re.compile(r"numero equivocado|se equivoc|\bno soy (esa|ese|la|el|quien)\b|no conozco a nadie")


def says_wrong_number(heard: str) -> bool:
    return bool(_WRONG_NUMBER.search(" ".join(words(heard))))


# The options of the app's Aval and Referencias steps (CreditProfileWizardRules.RELATIONSHIPS).
RELATIONSHIPS = {
    "familiar": r"\b(herman|mama\b|papa\b|padre|madre|hij[oa]|espos|marido|mujer\b|prim[oa]|ti[oa]s?\b|abuel|"
                r"cu[nñ]ad|sobrin|suegr|yerno|nuera|famili|padrastro|madrastra|pareja)",
    "amistad": r"\b(amig|amist|compadre|comadre|conocid)",
    "trabajo": r"\b(trabaj|jef[ea]|coleg|compa[nñ]er|patron|emplead|soci[oa]|oficina|laboral)",
    "vecindad": r"\b(vecin)",
}
