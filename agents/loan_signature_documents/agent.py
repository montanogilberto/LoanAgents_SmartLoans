"""Reads the borrower's INE and one page of their hand-signed loan contract or pagaré, and compares the
signatures by eye. Never decides: proof_documents/review.py and the backend (OpenCV on the crops) do.
Output: the aval's guarantor_documents schema plus documentType."""
from google.adk.agents import Agent
from google.genai import types

from agents.loan_signature_documents.prompt import INSTRUCTION
from agents.loan_signature_documents.schema import LoanSignatureDocuments

loan_signature_documents_agent = Agent(
    name="loan_signature_documents_agent",
    description="Transcribes the borrower's INE and signed loan contract/pagaré page and locates both signatures. Never decides.",
    model="gemini-2.5-flash",
    instruction=lambda _ctx: INSTRUCTION,
    output_schema=LoanSignatureDocuments,
    generate_content_config=types.GenerateContentConfig(temperature=0.0, top_p=0.1, top_k=1),
)
