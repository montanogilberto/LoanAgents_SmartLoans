"""Reads the aval's INE and signed guarantee document and compares the signatures by eye.
Never decides: proof_documents/review.py and the backend (OpenCV on the crops) do."""
from google.adk.agents import Agent
from google.genai import types

from agents.guarantor_documents.prompt import INSTRUCTION
from agents.guarantor_documents.schema import GuarantorDocuments

guarantor_documents_agent = Agent(
    name="guarantor_documents_agent",
    description="Transcribes the aval's INE and signed guarantee document and locates both signatures. Never decides.",
    model="gemini-2.5-flash",
    instruction=lambda _ctx: INSTRUCTION,
    output_schema=GuarantorDocuments,
    generate_content_config=types.GenerateContentConfig(temperature=0.0, top_p=0.1, top_k=1),
)
