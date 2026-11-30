"""POS catalog: runs the ticket, product-label and web-lookup agents and turns their output
into checked responses (reconcile, proposal, product matching). Advisory only."""
import json
import logging
import uuid

from google.genai.types import Content, Part

from agents.ticket_extraction.matching import match_product
from agents.ticket_extraction.proposal import build_proposal, evaluate
from agents.ticket_extraction.reconcile import normalize_line_items, payment_label, reconcile
from modules.agent_runtime import (
    _one_turn_session, _session_service, _strip_json_fences, _product_extraction_runner, _product_web_lookup_runner,
    _ticket_extraction_runner,
)
from modules.media import _sniff_image_mime
from schemas.common import RecordMatch
from schemas.pos_catalog import ExtractTicketResponse, ProductWebLookupRequest, TicketLineItemOut, TicketProposal, TicketVerdict

# Same logger name as before the split, so Azure log lines and searches don't change.
logger = logging.getLogger("main")


def _build_ticket_response(
    result: dict,
    supplier_match: RecordMatch | None = None,
    product_matches: list[RecordMatch] | None = None,
) -> ExtractTicketResponse:
    """Post-processing between the model's JSON and the API response: code-side
    checks (reconcile), payment label, date blanking. Pure — no I/O."""
    normalize_line_items(result)
    checks = reconcile(result)
    payment_type = str(result.get("paymentType", "NO_VISIBLE") or "NO_VISIBLE")
    merchant_name = str(result.get("merchantName", "") or "")
    raw_items = result["lineItems"]
    supplier_match = supplier_match or RecordMatch()
    if product_matches is None:
        product_matches = [RecordMatch() for _ in raw_items]

    response = ExtractTicketResponse(
        isPurchaseTicket=bool(result.get("isPurchaseTicket", False)),
        confidence=float(result.get("confidence", 0.0) or 0.0),
        merchantName=merchant_name,
        merchantRfc=str(result.get("merchantRfc", "") or ""),
        ticketNumber=str(result.get("ticketNumber", "") or ""),
        ticketDate=checks["ticketDate"],
        currency=str(result.get("currency", "MXN") or "MXN"),
        subtotal=float(result.get("subtotal", 0.0) or 0.0),
        tax=float(result.get("tax", 0.0) or 0.0),
        total=float(result.get("total", 0.0) or 0.0),
        paymentMethod=payment_label(payment_type),
        paymentType=payment_type,
        paymentTypeRaw=str(result.get("paymentTypeRaw", "") or ""),
        cardLast4=str(result.get("cardLast4", "") or "")[-4:],
        supplierMatch=supplier_match,
        lineItems=[
            TicketLineItemOut(
                code=i["code"],
                name=i["name"],
                quantity=float(i.get("quantity", 1.0) or 0.0),
                unitPrice=float(i.get("unitPrice", 0.0) or 0.0),
                lineTotal=float(i.get("lineTotal", 0.0) or 0.0),
                discount=float(i.get("discount", 0.0) or 0.0),
                needsReview=bool(i.get("needsReview", False)),
                productMatch=match,
            )
            for i, match in zip(raw_items, product_matches)
        ],
        unreadableFields=[str(f) for f in result.get("unreadableFields", [])],
        notes=[str(n) for n in result.get("notes", [])],
        itemsTotal=checks["itemsTotal"],
        totalMatchesItems=checks["totalMatchesItems"],
        issues=checks["issues"],
        needsReview=checks["needsReview"],
    )
    data = response.model_dump()
    proposal = build_proposal(data)
    response.proposal = TicketProposal(**proposal)
    response.verdict = TicketVerdict(**evaluate(data, proposal))
    return response


async def _extract_ticket_raw(ticket_bytes: bytes) -> tuple[object, dict]:
    """Runs the ticket agent on an image. Returns (raw, parsed): raw is exactly
    what the model left in session state (str or dict), parsed is that as a dict
    ({} when unusable). Split out so ticket_eval/ can record the model's own
    output before any of our post-processing touches it."""
    user_id = f"ticket-{uuid.uuid4()}"
    async with _one_turn_session(
        app_name="loan_agents_ticket",
        user_id=user_id,
        session_id=str(uuid.uuid4()),
        state={"ticket_extraction_result": "{}"},
    ) as session:
        message = Content(role="user", parts=[
            Part(text="Expense ticket photo is attached below."),
            Part.from_bytes(data=ticket_bytes, mime_type=_sniff_image_mime(ticket_bytes)),
        ])
        async for event in _ticket_extraction_runner.run_async(user_id=user_id, session_id=session.id, new_message=message):
            if event.is_final_response() and event.content:
                pass  # final text is read from session state via output_key below

        updated = await _session_service.get_session(app_name="loan_agents_ticket", user_id=user_id, session_id=session.id)
    raw = updated.state.get("ticket_extraction_result", "{}")
    try:
        result = json.loads(_strip_json_fences(raw)) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        result = {}
    if not isinstance(result, dict):
        return raw, {}
    # With output_schema, ADK leaves enum members (str subclasses) in state;
    # str() on one gives "PaymentType.EFECTIVO". A JSON round-trip reduces
    # them to plain strings so everything downstream sees the schema's values.
    return raw, json.loads(json.dumps(result, default=str))


async def _extract_product_label_raw(images: list[bytes]) -> dict:
    """Runs the product label agent on 1-3 photos; {} when unusable."""
    user_id = f"product-{uuid.uuid4()}"
    async with _one_turn_session(
        app_name="loan_agents_product",
        user_id=user_id,
        session_id=str(uuid.uuid4()),
        state={"product_extraction_result": "{}"},
    ) as session:
        parts = [Part(text=f"{len(images)} photo(s) of the SAME product are attached below.")]
        for n, img in enumerate(images, start=1):
            parts.append(Part(text=f"Photo {n}:"))
            parts.append(Part.from_bytes(data=img, mime_type=_sniff_image_mime(img)))
        message = Content(role="user", parts=parts)
        async for event in _product_extraction_runner.run_async(user_id=user_id, session_id=session.id, new_message=message):
            if event.is_final_response() and event.content:
                pass  # final text is read from session state via output_key below

        updated = await _session_service.get_session(app_name="loan_agents_product", user_id=user_id, session_id=session.id)
    raw = updated.state.get("product_extraction_result", "{}")
    try:
        result = json.loads(_strip_json_fences(raw)) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        result = {}
    if not isinstance(result, dict):
        return {}
    # Enum members -> plain strings (same reason as _extract_ticket_raw).
    return json.loads(json.dumps(result, default=str))


def _find_existing_product(checked: dict, products: list[dict]) -> tuple[RecordMatch, str]:
    """Exact barcode first (a GTIN identifies the product); otherwise the
    ticket agent's name matcher on the suggested name."""
    code = checked.get("barCode") or ""
    if code:
        for p in products:
            if str(p.get("barCode") or "").strip() == code:
                return RecordMatch(status="MATCHED", id=p.get("productId"), name=str(p.get("name") or ""), score=1.0), "barCode"
    name = checked.get("suggestedName") or ""
    if not name:
        return RecordMatch(), ""
    match = RecordMatch(**match_product(name, products))
    return match, ("name" if match.status in ("MATCHED", "AMBIGUOUS") else "")


async def _web_lookup_raw(req: ProductWebLookupRequest) -> tuple[dict, list[dict]]:
    """Runs the web lookup agent; (parsed JSON or {}, search sources). The reply
    is read from THIS turn's events (never a stale session value) and the sources
    from the events' grounding metadata, not from what the model says."""
    user_id = f"product-web-{uuid.uuid4()}"
    query = json.dumps({"store": req.merchantName, "itemCode": req.code, "ticketDescription": req.ticketName,
                        "country": req.country, "currency": req.currency}, ensure_ascii=False)
    text, sources, seen = "", [], set()
    async with _one_turn_session(
            app_name="loan_agents_product_web", user_id=user_id, session_id=str(uuid.uuid4())) as session:
        async for event in _product_web_lookup_runner.run_async(
                user_id=user_id, session_id=session.id, new_message=Content(role="user", parts=[Part(text=query)])):
            grounding = getattr(event, "grounding_metadata", None)
            for chunk in (getattr(grounding, "grounding_chunks", None) or []):
                web = getattr(chunk, "web", None)
                if web and web.uri and web.uri not in seen:
                    seen.add(web.uri)
                    sources.append({"title": web.title or "", "url": web.uri})
            if event.is_final_response() and event.content and event.content.parts:
                text = "".join(p.text or "" for p in event.content.parts if not getattr(p, "thought", False))
    try:
        parsed = json.loads(_strip_json_fences(text)) if text else {}
    except json.JSONDecodeError:
        logger.warning("web-lookup: reply was not JSON: %s", text[:300])
        parsed = {}
    return (parsed if isinstance(parsed, dict) else {}), sources
