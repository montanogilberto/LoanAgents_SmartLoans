"""No optional fields: anything unreadable comes back "" / [] / false rather than guessed."""
from typing import Literal

from pydantic import BaseModel


class GuarantorDocuments(BaseModel):
    ineName: str                    # full name as printed on the INE
    ineVigencia: str                # the "VIGENCIA" year range as printed, e.g. "2021 - 2031"
    ineSignatureBox: list[int]      # [ymin, xmin, ymax, xmax] 0-1000 on the INE image; [] if not found
    contractFolio: str              # the FOLIO printed on the contract, as printed
    contractSignerName: str         # the aval's name printed under the signature line
    contractHasSignature: bool      # a handwritten signature on the aval's signature line
    contractSignatureBox: list[int]  # [ymin, xmin, ymax, xmax] 0-1000 on the contract image; [] if none
    signaturesLookAlike: Literal["SAME", "DIFFERENT", "UNCLEAR"]
    confidence: float
    issues: list[str]
