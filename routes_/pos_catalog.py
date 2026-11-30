"""POS catalog: expense ticket reading, product label reading, product web lookup.
Advisory only: never creates an expense, supplier or product."""
import asyncio
import logging

from fastapi import APIRouter, HTTPException

from agents.product_extraction.reconcile import reconcile as reconcile_product_label
from agents.product_web_lookup.reconcile import reconcile_web_lookup
from agents.ticket_extraction.matching import MATCHED, match_product, match_supplier, parse_pack
from agents.ticket_extraction.reconcile import normalize_line_items
from modules.media import _resolve_image
from modules.pos_catalog import (
    _build_ticket_response, _extract_product_label_raw, _extract_ticket_raw, _find_existing_product, _web_lookup_raw,
)
from schemas.common import RecordMatch
from schemas.pos_catalog import (
    ExtractProductLabelRequest, ExtractProductLabelResponse, ExtractTicketRequest, ExtractTicketResponse,
    ProductWebLookupRequest, ProductWebLookupResponse,
)
from tools.backend_api import list_products, list_suppliers

# Same logger name as before the split, so Azure log lines and searches don't change.
logger = logging.getLogger("main")

router = APIRouter()


@router.post("/expenses/extract-ticket", response_model=ExtractTicketResponse)
async def extract_expense_ticket(req: ExtractTicketRequest) -> ExtractTicketResponse:
    """Reads an expense ticket photo and returns merchant, date, total, type of
    payment and per-product lines to pre-fill Nuevo Egreso. Advisory only —
    never creates the expense. Totals/dates are re-checked in code, and
    anything unreadable or inconsistent comes back in `issues` with
    needsReview=true rather than as a silently wrong value."""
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


@router.post("/products/extract-label", response_model=ExtractProductLabelResponse)
async def extract_product_label(req: ExtractProductLabelRequest) -> ExtractProductLabelResponse:
    """Reads photos of a physical product (front/back label) and returns brand,
    name, description, barcode, net content and expiration to pre-fill the POS
    "Nuevo Producto" form. Advisory only — never creates the product. The
    barcode check digit, unit and dates are verified in code; anything
    unreadable or inconsistent comes back in `issues` with needsReview=true."""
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


@router.post("/products/web-lookup", response_model=ProductWebLookupResponse)
async def product_web_lookup(req: ProductWebLookupRequest) -> ProductWebLookupResponse:
    """Searches the web for the product behind one ticket line (store item code +
    abbreviated description) and returns its full name, brand, content per piece
    and pieces per pack to pre-fill a new product. Advisory only — never creates
    the product; anything unconfirmed comes back in `issues` with needsReview."""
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
