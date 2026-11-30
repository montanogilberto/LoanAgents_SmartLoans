"""POS catalog: expense ticket reading, product label reading, product web lookup.
Advisory only: never creates an expense, supplier or product."""
from fastapi import APIRouter

from modules import pos_catalog
from schemas.pos_catalog import (
    ExtractProductLabelRequest, ExtractProductLabelResponse, ExtractTicketRequest, ExtractTicketResponse,
    ProductWebLookupRequest, ProductWebLookupResponse,
)

router = APIRouter()


@router.post("/expenses/extract-ticket", response_model=ExtractTicketResponse)
async def extract_expense_ticket(req: ExtractTicketRequest) -> ExtractTicketResponse:
    """Reads an expense ticket photo and returns merchant, date, total, type of
    payment and per-product lines to pre-fill Nuevo Egreso. Advisory only —
    never creates the expense. Totals/dates are re-checked in code, and
    anything unreadable or inconsistent comes back in `issues` with
    needsReview=true rather than as a silently wrong value."""
    return await pos_catalog.extract_expense_ticket(req)


@router.post("/products/extract-label", response_model=ExtractProductLabelResponse)
async def extract_product_label(req: ExtractProductLabelRequest) -> ExtractProductLabelResponse:
    """Reads photos of a physical product (front/back label) and returns brand,
    name, description, barcode, net content and expiration to pre-fill the POS
    "Nuevo Producto" form. Advisory only — never creates the product. The
    barcode check digit, unit and dates are verified in code; anything
    unreadable or inconsistent comes back in `issues` with needsReview=true."""
    return await pos_catalog.extract_product_label(req)


@router.post("/products/web-lookup", response_model=ProductWebLookupResponse)
async def product_web_lookup(req: ProductWebLookupRequest) -> ProductWebLookupResponse:
    """Searches the web for the product behind one ticket line (store item code +
    abbreviated description) and returns its full name, brand, content per piece
    and pieces per pack to pre-fill a new product. Advisory only — never creates
    the product; anything unconfirmed comes back in `issues` with needsReview."""
    return await pos_catalog.product_web_lookup(req)
