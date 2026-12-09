"""ID document types for /extract-id-fields and /validate-face (2026-12-07).
Does not call Gemini."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from agents.id_document.document_types import (
    DRIVER_LICENSE, INE, PASSPORT, clean_document_number, has_back_side, normalize_document_type,
)


@pytest.mark.parametrize("value, expected", [
    ("INE", INE), ("Passport", PASSPORT), ("Driver License", DRIVER_LICENSE),
    ("pasaporte", PASSPORT), ("Licencia de Conducir", DRIVER_LICENSE),
    # Older callers send nothing; anything unknown stays INE.
    ("", INE), (None, INE), ("credencial", INE),
])
def test_normalize_document_type(value, expected):
    assert normalize_document_type(value) == expected


def test_only_passport_has_no_back_side():
    assert not has_back_side("Passport")
    assert has_back_side("INE") and has_back_side("Driver License")


@pytest.mark.parametrize("value, expected", [
    (" g 1234-5678 ", "G12345678"), ("A12", ""), ("X" * 21, ""), (None, ""),
])
def test_clean_document_number(value, expected):
    assert clean_document_number(value) == expected
