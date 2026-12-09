"""Which identity document a capture is: INE, passport or driver's license.

The app sends its own names ('INE', 'Passport', 'Driver License'); older
callers send nothing, which means INE (the only document before 2026-12-07).
"""
import re

INE = "INE"
PASSPORT = "PASSPORT"
DRIVER_LICENSE = "DRIVER_LICENSE"

# What the model is told the attached image is.
DOCUMENT_LABELS = {
    INE: "INE (Mexican voter ID card)",
    PASSPORT: "PASSPORT (data page with the photo)",
    DRIVER_LICENSE: "DRIVER'S LICENSE (Mexican state license)",
}

_ALIASES = {
    "INE": INE, "IFE": INE,
    "PASSPORT": PASSPORT, "PASAPORTE": PASSPORT,
    "DRIVERLICENSE": DRIVER_LICENSE, "DRIVERSLICENSE": DRIVER_LICENSE,
    "LICENCIA": DRIVER_LICENSE, "LICENCIADECONDUCIR": DRIVER_LICENSE,
}


def normalize_document_type(value) -> str:
    """INE / PASSPORT / DRIVER_LICENSE. Empty or unknown → INE (old callers)."""
    key = re.sub(r"[^A-Z]", "", str(value or "").upper())
    return _ALIASES.get(key, INE)


def has_back_side(document_type: str) -> bool:
    """A passport is read from its data page only."""
    return normalize_document_type(document_type) != PASSPORT


def clean_document_number(value) -> str:
    """Passport / license number as printed: letters and digits only, 5–20
    long, else ''. The model returns '' when it can't read it."""
    cleaned = re.sub(r"[^A-Z0-9]", "", str(value or "").upper())
    return cleaned if 5 <= len(cleaned) <= 20 else ""
