"""The aval's schema plus which loan document image 2 is. No optional fields: unreadable = "" / [] / false."""
from typing import Literal

from agents.guarantor_documents.schema import GuarantorDocuments


class LoanSignatureDocuments(GuarantorDocuments):
    documentType: Literal["LOAN_CONTRACT", "PROMISSORY_NOTE", "UNKNOWN"]
