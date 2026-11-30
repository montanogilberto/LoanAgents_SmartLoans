"""POS catalog: runs the ticket, product-label and web-lookup agents and turns their output
into checked responses (reconcile, proposal, product matching). Endpoints in routes_/pos_catalog.py.
Advisory only."""
import asyncio
import json
import logging
import uuid

from fastapi import HTTPException
from google.genai.types import Content, Part

from agents.product_extraction.reconcile import reconcile as reconcile_product_label
from agents.product_web_lookup.reconcile import reconcile_web_lookup
from agents.ticket_extraction.matching import match_product, match_supplier, MATCHED, parse_pack
from agents.ticket_extraction.proposal import build_proposal, evaluate
from agents.ticket_extraction.reconcile import normalize_line_items, payment_label, reconcile
from modules.agent_runtime import (
    _json_output, _one_turn_session, _product_extraction_runner, _product_web_lookup_runner, _run_agent_once,
    _strip_json_fences, _ticket_extraction_runner,
)
from modules.media import _resolve_image, _sniff_image_mime
from schemas.common import RecordMatch
from schemas.pos_catalog import (
    ExtractProductLabelRequest, ExtractProductLabelResponse, ExtractTicketRequest, ExtractTicketResponse,
    ProductWebLookupRequest, ProductWebLookupResponse, TicketLineItemOut, TicketProposal, TicketVerdict,
)
from tools.backend_api import list_products, list_suppliers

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
    message = Content(role="user", parts=[
        Part(text="Expense ticket photo is attached below."),
        Part.from_bytes(data=ticket_bytes, mime_type=_sniff_image_mime(ticket_bytes)),
    ])
    state = await _run_agent_once(_ticket_extraction_runner, app_name="loan_agents_ticket", user_id=user_id, message=message,
                                  state={"ticket_extraction_result": "{}"})
    raw, result = _json_output(state, "ticket_extraction_result")
    if not isinstance(result, dict):
        return raw, {}
    # With output_schema, ADK leaves enum members (str subclasses) in state;
    # str() on one gives "PaymentType.EFECTIVO". A JSON round-trip reduces
    # them to plain strings so everything downstream sees the schema's values.
    return raw, json.loads(json.dumps(result, default=str))


async def _extract_product_label_raw(images: list[bytes]) -> dict:
    """Runs the product label agent on 1-3 photos; {} when unusable."""
    user_id = f"product-{uuid.uuid4()}"
    parts = [Part(text=f"{len(images)} photo(s) of the SAME product are attached below.")]
    for n, img in enumerate(images, start=1):
        parts.append(Part(text=f"Photo {n}:"))
        parts.append(Part.from_bytes(data=img, mime_type=_sniff_image_mime(img)))
    message = Content(role="user", parts=parts)
    state = await _run_agent_once(_product_extraction_runner, app_name="loan_agents_product", user_id=user_id, message=message,
                                  state={"product_extraction_result": "{}"})
    raw, result = _json_output(state, "product_extraction_result")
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


async def extract_expense_ticket(req: ExtractTicketRequest) -> ExtractTicketResponse:
    ticket_bytes = await _resolve_image(req.ticketUrl, req.ticketBase64)
    if not ticket_bytes:
        raise HTTPException(status_code=400, detail="ticketUrl or ticketBase64 is required")

    raw, result = await _extract_ticket_raw(ticket_bytes)

    if not result:
        return _build_ticket_response(result)

    merchant_name = str(result.get("merchantName", "") or "")
    raw_items = normalize_line_items(result)

    supplier_match = RecordMatch()
    product_matches = [RecordMatch() for _ in raw_items]
    if req.companyId is not None:
        # Lookups are blocking HTTP calls; run them off the event loop, and
        # never let a backend hiccup fail an otherwise good extraction.
        suppliers, products = await asyncio.gather(
            asyncio.to_thread(list_suppliers, req.companyId),
            asyncio.to_thread(list_products, req.companyId),
            return_exceptions=True,
        )
        if isinstance(suppliers, Exception):
            logger.warning("extract-ticket: supplier lookup failed: %s", suppliers)
        else:
            supplier_match = RecordMatch(**match_supplier(merchant_name, suppliers))
        if isinstance(products, Exception):
            logger.warning("extract-ticket: product lookup failed: %s", products)
        else:
            product_matches = [RecordMatch(**match_product(i["name"], products, i["code"])) for i in raw_items]

    return _build_ticket_response(result, supplier_match, product_matches)


MAX_PRODUCT_PHOTOS = 3


async def extract_product_label(req: ExtractProductLabelRequest) -> ExtractProductLabelResponse:
    photos = req.photos[:MAX_PRODUCT_PHOTOS]
    images = [b for b in await asyncio.gather(*(_resolve_image(p.url, p.base64) for p in photos)) if b]
    if not images:
        raise HTTPException(status_code=400, detail="at least one photo (url or base64) is required")

    result = await _extract_product_label_raw(images)
    if not result:
        return ExtractProductLabelResponse(issues=["No se pudo leer la etiqueta; intenta con otra foto."])

    checked = reconcile_product_label(result)
    existing, matched_by = RecordMatch(), ""
    if req.companyId is not None and checked["isProduct"]:
        try:
            products = await asyncio.to_thread(list_products, req.companyId)
        except Exception as exc:  # a lookup hiccup never fails a good reading
            logger.warning("extract-label: product lookup failed: %s", exc)
        else:
            existing, matched_by = _find_existing_product(checked, products)
            if matched_by == "barCode":
                checked["issues"].append(
                    f"Este código de barras ya está registrado como «{existing.name}» (#{existing.id}).")
                checked["needsReview"] = True

    return ExtractProductLabelResponse(**checked, existingProduct=existing, matchedBy=matched_by)


async def product_web_lookup(req: ProductWebLookupRequest) -> ProductWebLookupResponse:
    code, ticket_name = req.code.strip(), req.ticketName.strip()
    if not code and not ticket_name:
        raise HTTPException(status_code=400, detail="code or ticketName is required")

    raw, sources = await _web_lookup_raw(req)
    checked = reconcile_web_lookup(raw, sources, parse_pack(ticket_name))

    existing = RecordMatch()
    if req.companyId is not None and checked["found"]:
        try:
            products = await asyncio.to_thread(list_products, req.companyId)
        except Exception as exc:  # a lookup hiccup never fails a good search
            logger.warning("web-lookup: product lookup failed: %s", exc)
        else:
            match = RecordMatch(**match_product(checked["suggestedName"] or checked["fullName"], products, code))
            if match.status == MATCHED:
                existing = match
                checked["issues"].append(f"Ya existe en tu catálogo como «{match.name}» (#{match.id}).")
                checked["needsReview"] = True

    return ProductWebLookupResponse(**checked, existingProduct=existing, currency=req.currency)
