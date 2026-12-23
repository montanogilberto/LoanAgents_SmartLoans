"""
Why Gemini failed, as a short code the caller can act on.

Before 2026-12-15 any Gemini error left /support/whatsapp-reservations as a bare 500,
so "the account has no credit" looked the same as a passing outage. The route now answers
503 with {"detail": {"code": ...}} and smartloans_backend/modules/whatsappReservations.py
puts the reason in the staff alert.
"""
from google.adk.models.google_llm import Gemini
from google.genai import types
from google.genai.errors import APIError

NO_CREDIT = "model_no_credit"      # Google says it is the balance, billing or spending cap
QUOTA = "model_quota"              # 429 that may be a rate limit or the balance: Google's text doesn't say
KEY_REJECTED = "model_key"         # invalid, expired or unauthorized API key
UNAVAILABLE = "model_unavailable"  # anything else on Google's side

_NO_CREDIT_WORDS = ("prepay", "credits are depleted", "spending cap", "spend cap",
                    "billing account", "billing to be enabled", "billing is disabled")


TURN_TIMEOUT = "turn_timeout"          # our own limit for the whole turn
MODEL_CALL_LIMIT = "model_call_limit"  # the agent kept calling tools without answering


class TurnAborted(Exception):
    """The turn was stopped by one of our limits. `code` goes to the caller, like Gemini's."""
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def model_error_code(error: APIError) -> str:
    message = str(error.message or "").lower()
    if error.code in (402, 403, 429) and any(words in message for words in _NO_CREDIT_WORDS):
        return NO_CREDIT
    if error.code == 429:
        return QUOTA
    if error.code in (401, 403) or (error.code == 400 and "api key" in message):
        return KEY_REJECTED
    return UNAVAILABLE


def gemini_with_retry(model: str) -> Gemini:
    """The model with ONE retry of a passing Google failure. Never of a 429: without
    credit or quota a second call fails too and only delays the customer."""
    return Gemini(model=model, retry_options=types.HttpRetryOptions(
        attempts=2, initial_delay=1, max_delay=2, http_status_codes=[500, 502, 503, 504]))
