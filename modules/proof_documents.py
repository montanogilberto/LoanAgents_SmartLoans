"""
Comprobantes vs INE (included by main.py). Server-to-server only.

    POST /proof-documents/address   utility bill  → holder + address vs INE
    POST /proof-documents/payroll   payslip       → worker + CURP vs INE

Off unless PROOF_DOCUMENTS_ENABLED=1, and then only with X-Worker-Key: the INE
data must come from smartloans_backend, never from the applicant's device.
Proposes only; nothing is stored here and no document content is logged.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import Header, HTTPException
from google.genai.types import Content, Part

from agents.guarantor_documents import guarantor_documents_agent
from agents.loan_signature_documents import loan_signature_documents_agent
from agents.payroll_receipt import payroll_receipt_agent
from agents.proof_of_address import proof_of_address_agent
from config import settings
from metering import MeteredRunner
from modules.sessions import _drop_session, _session_service
from agents.id_document.document_types import DOCUMENT_LABELS, normalize_document_type
from proof_documents.review import review_address, review_guarantor, review_payroll
from schemas.proof_documents import (
    GuarantorRequest, GuarantorResponse, LoanSignatureResponse, MAX_BYTES, ProofRequest, ProofResponse,
)


logger = logging.getLogger("proof_documents_api")  # pre-split name, so logs don't change


APP_NAME = "loan_agents_proof_documents"


TIMEOUT_S = 27   # the backend gives agents 30 s




_address_runner = MeteredRunner(agent=proof_of_address_agent, app_name=APP_NAME, session_service=_session_service)


_payroll_runner = MeteredRunner(agent=payroll_receipt_agent, app_name=APP_NAME, session_service=_session_service)


_guarantor_runner = MeteredRunner(agent=guarantor_documents_agent, app_name=APP_NAME, session_service=_session_service)


_loan_signature_runner = MeteredRunner(agent=loan_signature_documents_agent, app_name=APP_NAME, session_service=_session_service)


def _authorized(x_worker_key: str = Header(default="")) -> None:
    if os.environ.get("PROOF_DOCUMENTS_ENABLED") != "1" or not settings.WORKER_KEY:
        raise HTTPException(503, "proof documents is disabled")
    if not hmac.compare_digest(x_worker_key.encode(), settings.WORKER_KEY.encode()):
        raise HTTPException(401, "unauthorized")


def detect_mime(data: bytes) -> str | None:
    """From the bytes, never from the declared type."""
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[4:8] == b"ftyp" and data[8:12] in (b"heic", b"heix", b"mif1"):
        return "image/heic"
    return None


def _decode(document: str) -> tuple[bytes, str]:
    raw = document.split(",", 1)[-1] if document.startswith("data:") else document
    try:
        data = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(400, "documentBase64 is not valid base64")
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "document is larger than 10 MB")
    mime = detect_mime(data)
    if not mime:
        raise HTTPException(415, "document must be a PDF, JPEG, PNG, WEBP or HEIC")
    return data, mime


async def _read(runner: MeteredRunner, data: bytes, mime: str, *more: tuple[bytes, str],
                text_prompt: str = "Lee este documento.") -> dict:
    user_id = f"proof-{uuid.uuid4()}"
    session = await _session_service.create_session(app_name=APP_NAME, user_id=user_id)
    images = [Part.from_bytes(data=data, mime_type=mime)] + [Part.from_bytes(data=d, mime_type=m) for d, m in more]
    message = Content(role="user", parts=[*images, Part(text=text_prompt)])
    text = ""

    async def run() -> None:
        nonlocal text
        async for event in runner.run_async(user_id=user_id, session_id=session.id, new_message=message):
            if event.is_final_response() and event.content and event.content.parts:
                text = "".join(p.text or "" for p in event.content.parts if not p.thought)

    try:
        await asyncio.wait_for(run(), TIMEOUT_S)
    except TimeoutError:
        raise HTTPException(504, "document reading timed out")
    except Exception as e:  # noqa: BLE001 — type only: the message could carry document content
        logger.warning("[proof-documents] reading failed: %s", type(e).__name__)
        raise HTTPException(502, "document reading failed")
    finally:   # the session holds the whole document
        await _drop_session(app_name=APP_NAME, user_id=user_id, session_id=session.id)
    try:
        result = json.loads(text)
    except json.JSONDecodeError:
        return {}
    return result if isinstance(result, dict) else {}


async def _handle(req: ProofRequest, runner: MeteredRunner, review, agent_name: str) -> ProofResponse:
    data, mime = _decode(req.documentBase64)
    doc = await _read(runner, data, mime)
    today = datetime.now(timezone(timedelta(hours=-7))).date()   # Hermosillo
    result = review(doc, req.ine.model_dump(), today, req.maxAgeDays)
    return ProofResponse(**result, agentName=agent_name, contentHash=hashlib.sha256(data).hexdigest())


async def check_address(req: ProofRequest) -> ProofResponse:
    return await _handle(req, _address_runner, review_address, proof_of_address_agent.name)


async def check_payroll(req: ProofRequest) -> ProofResponse:
    return await _handle(req, _payroll_runner, review_payroll, payroll_receipt_agent.name)


async def check_guarantor(req: GuarantorRequest) -> GuarantorResponse:
    ine, ine_mime = _decode(req.ineBase64)
    contract, contract_mime = _decode(req.contractBase64)
    if "pdf" in ine_mime or "pdf" in contract_mime:
        raise HTTPException(415, "photos (JPEG/PNG) are required to compare signatures")
    second = ("firma dibujada en pantalla por el aval (sin documento ni folio)" if req.signatureMode == "SCREEN"
              else "documento de garantía firmado")
    first = DOCUMENT_LABELS[normalize_document_type(req.documentType)]
    doc = await _read(_guarantor_runner, ine, ine_mime, (contract, contract_mime),
                      text_prompt=f"Imagen 1: identificación del aval — {first}. Imagen 2: {second}.")
    today = datetime.now(timezone(timedelta(hours=-7))).date()   # Hermosillo
    result = review_guarantor(doc, req.expectedName, req.contractFolio, today)
    return GuarantorResponse(**result, agentName=guarantor_documents_agent.name)


async def check_loan_signature(req: GuarantorRequest) -> LoanSignatureResponse:
    ine, ine_mime = _decode(req.ineBase64)
    page, page_mime = _decode(req.contractBase64)
    if "pdf" in ine_mime or "pdf" in page_mime:
        raise HTTPException(415, "photos (JPEG/PNG) are required to compare signatures")
    doc = await _read(_loan_signature_runner, ine, ine_mime, (page, page_mime),
                      text_prompt="Imagen 1: INE. Imagen 2: contrato o pagaré firmado por el prestatario.")
    today = datetime.now(timezone(timedelta(hours=-7))).date()   # Hermosillo
    result = review_guarantor(doc, req.expectedName, req.contractFolio, today)
    kind = doc.get("documentType")
    return LoanSignatureResponse(**result, agentName=loan_signature_documents_agent.name,
                                 documentType=kind if kind in ("LOAN_CONTRACT", "PROMISSORY_NOTE") else "UNKNOWN")
